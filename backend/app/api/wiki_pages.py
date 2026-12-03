"""Admin-only review of existing Wiki pages, not a publishing workflow.

The models have no draft/published state. All pages exposed here must therefore
be treated as review material; this router must be explicitly mounted by a caller.
"""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.security import get_current_user, oauth2_scheme, require_role
from backend.app.services.model_factory import create_model, invoke_text
from backend.app.services.wiki_draft_persistence import WikiDraftDuplicateError, persist_draft
from backend.app.services.wiki_evidence_repository import load_source_evidence
from backend.app.services.wiki_generate import generate_drafts
from backend.app.services.wiki_store import (
    WikiConflictError,
    diff_revisions,
    edit_page,
    publish_page,
    rollback_page,
)
from backend.db.knowledge_models import KnowledgeBase, KnowledgeChunk, KnowledgeSource
from backend.db.models import Role, User
from backend.db.session import get_db, get_session_factory
from backend.db.wiki_models import WikiPage

router = APIRouter(prefix="/knowledge-bases/{knowledge_base_id}/wiki-pages", tags=["wiki-review"])


class GenerateWikiDrafts(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_id: str = Field(min_length=1, max_length=36, strict=True)
    # Required literal: callers explicitly acknowledge potentially billable model usage.
    confirm_model_costs: Literal[True]

    @field_validator("confirm_model_costs", mode="before")
    @classmethod
    def require_explicit_true(cls, value):
        if value is not True:
            raise ValueError("explicit consent required")
        return value


class EditWikiPage(BaseModel):
    expected_version: int = Field(ge=1)
    title: str = Field(min_length=1, max_length=512)
    content: str = Field(min_length=1)


def authorize_wiki_generation(token: str = Depends(oauth2_scheme)) -> tuple[str, str]:
    """Authenticate in a short-lived session before paid model work."""
    with get_session_factory()() as auth_session:
        current_user = get_current_user(token=token, session=auth_session)
        if current_user.role != Role.admin:
            raise HTTPException(status_code=403, detail="权限不足")
        return token, current_user.id


def _reauthorize_wiki_generation(auth: tuple[str, str]) -> None:
    """Recheck token and the same admin against a fresh database session."""
    token, initial_user_id = auth
    with get_session_factory()() as auth_session:
        current_user = get_current_user(token=token, session=auth_session)
        if current_user.id != initial_user_id:
            raise HTTPException(
                status_code=401,
                detail="无效或过期的凭据",
                headers={"WWW-Authenticate": "Bearer"},
            )
        if current_user.role != Role.admin:
            raise HTTPException(status_code=403, detail="权限不足")


def _check_kb(session: Session, kb_id: str) -> None:
    if session.get(KnowledgeBase, kb_id) is None:
        raise HTTPException(status_code=404, detail="知识库不存在")


def _page(session: Session, kb_id: str, page_id: str) -> WikiPage:
    page = session.scalar(
        select(WikiPage).where(
            WikiPage.id == page_id,
            WikiPage.knowledge_base_id == kb_id,
        )
    )
    if page is None:
        raise HTTPException(status_code=404, detail="Wiki 页面不存在")
    return page


def _check_evidence(session: Session, kb_id: str, refs: object) -> None:
    # Fail closed on malformed, missing, empty, foreign or stale references.
    if not isinstance(refs, list) or not refs:
        raise HTTPException(status_code=409, detail="Wiki 证据无效或不可用")
    for ref in refs:
        if (
            not isinstance(ref, dict)
            or not isinstance(ref.get("chunk_id"), str)
            or not ref["chunk_id"]
            or not isinstance(ref.get("document_id"), str)
            or not ref["document_id"]
        ):
            raise HTTPException(status_code=409, detail="Wiki 证据无效或不可用")
        chunk = session.scalar(
            select(KnowledgeChunk)
            .join(
                KnowledgeSource,
                KnowledgeChunk.source_id == KnowledgeSource.id,
            )
            .where(
                KnowledgeChunk.id == ref["chunk_id"],
                KnowledgeSource.id == ref["document_id"],
                KnowledgeSource.knowledge_base_id == kb_id,
            )
        )
        if chunk is None or not chunk.content.strip():
            raise HTTPException(status_code=409, detail="Wiki 证据无效或不可用")


def _serialize(page: WikiPage) -> dict:
    # Return only the recognized citation fields, not arbitrary stored JSON.
    return {
        "id": page.id,
        "knowledge_base_id": page.knowledge_base_id,
        "slug": page.slug,
        "title": page.title,
        "page_type": page.page_type,
        "content": page.content,
        "version": page.version,
        "evidence_refs": [
            {"chunk_id": ref["chunk_id"], "document_id": ref["document_id"]}
            for ref in page.evidence_refs
        ],
    }


@router.get("")
def list_pages(
    knowledge_base_id: str,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    session: Session = Depends(get_db),
    user: User = Depends(require_role(Role.admin)),
):
    _check_kb(session, knowledge_base_id)
    pages = session.scalars(
        select(WikiPage)
        .where(
            WikiPage.knowledge_base_id == knowledge_base_id,
        )
        .order_by(WikiPage.id)
        .offset(offset)
        .limit(limit)
    ).all()
    for page in pages:
        _check_evidence(session, knowledge_base_id, page.evidence_refs)
    return [_serialize(page) for page in pages]


@router.post("/generate")
async def generate_pages(
    knowledge_base_id: str,
    payload: GenerateWikiDrafts,
    session: Session = Depends(get_db),
    auth: tuple[str, str] = Depends(authorize_wiki_generation),
):
    """Generate and atomically store review-only drafts; never publish them."""
    try:
        _check_kb(session, knowledge_base_id)
        source = session.scalar(
            select(KnowledgeSource.id).where(
                KnowledgeSource.id == payload.source_id,
                KnowledgeSource.knowledge_base_id == knowledge_base_id,
            )
        )
        if source is None:
            raise HTTPException(status_code=404, detail="知识来源不存在")

        # Materialize scoped evidence and release the read transaction before
        # awaiting any paid model call. Persistence rechecks the evidence.
        evidence = load_source_evidence(
            session, knowledge_base_id=knowledge_base_id, source_id=payload.source_id,
        )
        session.rollback()
        # Lazily create the model only if generation actually needs it.
        model = None

        async def generate(prompt: str) -> str:
            nonlocal model
            _reauthorize_wiki_generation(auth)
            if model is None:
                model = create_model(temperature=0.1, max_tokens=8000)
            text, _usage = await invoke_text(model, prompt)
            return text

        drafts = await generate_drafts(
            evidence, knowledge_base_id=knowledge_base_id, generate=generate,
        )
        _reauthorize_wiki_generation(auth)
        _check_kb(session, knowledge_base_id)
        pages = []
        for draft in drafts:
            if not draft.topic.evidence or any(
                e.document_id != payload.source_id or e.knowledge_base_id != knowledge_base_id
                for e in draft.topic.evidence
            ):
                raise ValueError("invalid source evidence")
            pages.append(persist_draft(session, knowledge_base_id=knowledge_base_id, draft=draft))
        result = {"status": "needs_review", "drafts": [_serialize(page) for page in pages]}
        session.commit()
        return result
    except HTTPException:
        session.rollback()
        raise
    except (WikiDraftDuplicateError, IntegrityError):
        session.rollback()
        raise HTTPException(status_code=409, detail="Wiki 草稿冲突") from None
    except LookupError:
        session.rollback()
        raise HTTPException(status_code=404, detail="知识来源不存在") from None
    except Exception:
        session.rollback()
        raise HTTPException(status_code=500, detail="Wiki 草稿生成失败") from None


@router.get("/diagnostics")
def diagnose_pages(
    knowledge_base_id: str,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    session: Session = Depends(get_db),
    user: User = Depends(require_role(Role.admin)),
):
    """Return a paged, admin-only view of page validity.

    Valid pages use the normal, explicitly allowlisted representation.  Invalid
    pages are deliberately reduced to an identifier and status so malformed
    stored JSON cannot make titles, body text, or citation references visible.
    """
    _check_kb(session, knowledge_base_id)
    pages = session.scalars(
        select(WikiPage)
        .where(WikiPage.knowledge_base_id == knowledge_base_id)
        .order_by(WikiPage.id)
        .offset(offset)
        .limit(limit)
    ).all()
    result = []
    for page in pages:
        try:
            _check_evidence(session, knowledge_base_id, page.evidence_refs)
        except HTTPException:
            result.append({"id": page.id, "status": "invalid"})
        else:
            result.append({**_serialize(page), "status": "valid"})
    return result


@router.get("/{page_id}")
def get_page(
    knowledge_base_id: str,
    page_id: str,
    session: Session = Depends(get_db),
    user: User = Depends(require_role(Role.admin)),
):
    _check_kb(session, knowledge_base_id)
    page = _page(session, knowledge_base_id, page_id)
    _check_evidence(session, knowledge_base_id, page.evidence_refs)
    return _serialize(page)


@router.put("/{page_id}")
def update_page(
    knowledge_base_id: str,
    page_id: str,
    payload: EditWikiPage,
    session: Session = Depends(get_db),
    user: User = Depends(require_role(Role.admin)),
):
    _check_kb(session, knowledge_base_id)
    page = _page(session, knowledge_base_id, page_id)
    _check_evidence(session, knowledge_base_id, page.evidence_refs)
    try:
        page = edit_page(
            session,
            page_id=page_id,
            knowledge_base_id=knowledge_base_id,
            expected_version=payload.expected_version,
            title=payload.title,
            content=payload.content,
        )
        session.commit()
    except WikiConflictError:
        session.rollback()
        raise HTTPException(status_code=409, detail="Wiki 版本冲突") from None
    except ValueError:
        session.rollback()
        raise HTTPException(status_code=422, detail="Wiki 标题和内容不能为空") from None
    except LookupError:
        session.rollback()
        raise HTTPException(status_code=404, detail="Wiki 页面不存在") from None
    return _serialize(page)


class PublishWikiPage(BaseModel):
    expected_version: int = Field(ge=1)


class RollbackWikiPage(BaseModel):
    expected_version: int = Field(ge=1)
    target_version: int = Field(ge=1)


@router.post("/{page_id}/publish")
def publish_wiki_page(
    knowledge_base_id: str,
    page_id: str,
    payload: PublishWikiPage,
    session: Session = Depends(get_db),
    user: User = Depends(require_role(Role.admin)),
):
    _check_kb(session, knowledge_base_id)
    page = _page(session, knowledge_base_id, page_id)
    _check_evidence(session, knowledge_base_id, page.evidence_refs)
    try:
        updated = publish_page(
            session,
            page_id=page_id,
            knowledge_base_id=knowledge_base_id,
            expected_version=payload.expected_version,
        )
        session.commit()
    except WikiConflictError:
        session.rollback()
        raise HTTPException(status_code=409, detail="Wiki 版本冲突") from None
    return {
        **_serialize(updated),
        "status": updated.status,
        "published_version": updated.published_version,
    }


@router.post("/{page_id}/rollback")
def rollback_wiki_page(
    knowledge_base_id: str,
    page_id: str,
    payload: RollbackWikiPage,
    session: Session = Depends(get_db),
    user: User = Depends(require_role(Role.admin)),
):
    _check_kb(session, knowledge_base_id)
    try:
        updated = rollback_page(
            session,
            page_id=page_id,
            knowledge_base_id=knowledge_base_id,
            target_version=payload.target_version,
            expected_version=payload.expected_version,
        )
        session.commit()
    except WikiConflictError:
        session.rollback()
        raise HTTPException(status_code=409, detail="Wiki 版本冲突") from None
    except LookupError as exc:
        session.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from None
    return _serialize(updated)


@router.get("/{page_id}/diff")
def diff_wiki_page(
    knowledge_base_id: str,
    page_id: str,
    from_version: int = Query(ge=1),
    to_version: int = Query(ge=1),
    session: Session = Depends(get_db),
    user: User = Depends(require_role(Role.admin)),
):
    _check_kb(session, knowledge_base_id)
    try:
        return diff_revisions(
            session,
            page_id=page_id,
            knowledge_base_id=knowledge_base_id,
            from_version=from_version,
            to_version=to_version,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
