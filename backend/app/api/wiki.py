"""WeKnora-aligned Wiki Browser, Folders, Two-Pass Ingest, Lint, Revisions, & Graph API."""

from __future__ import annotations

import logging
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.config import Settings, get_settings
from backend.app.security import require_kb_role
from backend.app.services.model_factory import create_model, invoke_text
from backend.app.services.wiki_graph import build_wiki_graph
from backend.app.services.wiki_ingest import (
    _finalize_wiki_kb,
    _slugify,
    ingest_kb_wiki_two_pass,
)
from backend.app.services.wiki_lint import compute_wiki_health
from backend.app.services.wiki_store import (
    WikiConflictError,
    WikiShrinkGuardError,
    compute_folder_category_path,
    diff_revisions,
    edit_page,
    ensure_folder_chain,
    list_revisions,
    move_page_to_folder,
    prune_empty_folders,
    publish_page,
    rebuild_kb_in_links,
    rollback_page,
)
from backend.db.knowledge_models import KbRole, KnowledgeBase, KnowledgeChunk, KnowledgeSource
from backend.db.models import User
from backend.db.session import get_db
from backend.db.wiki_models import WikiFolder, WikiPage

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/knowledge-bases/{knowledge_base_id}/wiki", tags=["wiki"])


class CreateWikiPageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=512)
    slug: str | None = Field(default=None, max_length=255)
    page_type: Literal["entity", "concept", "summary", "index", "synthesis", "comparison"] = (
        "concept"
    )
    summary: str = Field(default="", max_length=1000)
    content: str = Field(min_length=1)
    folder_id: str | None = Field(default=None, max_length=36)
    aliases: list[str] = Field(default_factory=list)


class UpdateWikiPageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    title: str = Field(min_length=1, max_length=512)
    summary: str | None = Field(default=None, max_length=1000)
    content: str = Field(min_length=1)
    aliases: list[str] | None = None


class VersionExpectationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1)


class RollbackWikiRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1)
    target_version: int = Field(ge=1)


class CreateFolderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path_labels: list[str] = Field(min_length=1, max_length=3)


class MovePageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    slug: str = Field(min_length=1, max_length=255)
    folder_id: str | None = Field(default=None, max_length=36)


class WikiIngestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_ids: list[str] | None = None
    granularity: Literal["focused", "standard", "exhaustive"] = "standard"
    language: str = Field(default="zh-CN", min_length=2, max_length=32)
    confirm_model_costs: Literal[True]

    @field_validator("confirm_model_costs", mode="before")
    @classmethod
    def _require_true(cls, value):
        if value is not True:
            raise ValueError("explicit consent required")
        return value


def _serialize_summary(page: WikiPage) -> dict[str, Any]:
    return {
        "id": page.id,
        "knowledge_base_id": page.knowledge_base_id,
        "slug": page.slug,
        "title": page.title,
        "page_type": page.page_type,
        "summary": page.summary or "",
        "version": page.version,
        "status": page.status,
        "published_version": page.published_version,
        "human_edited": bool(page.human_edited),
        "last_edit_source": page.last_edit_source,
        "folder_id": page.folder_id,
        "category_path": list(page.category_path or []),
        "aliases": list(page.aliases or []),
        "in_links": list(page.in_links or []),
        "out_links": list(page.out_links or []),
        "source_refs": list(page.source_refs or []),
        "chunk_refs": list(page.chunk_refs or []),
        "evidence_refs": list(page.evidence_refs or []),
        "updated_at": page.updated_at.isoformat() if page.updated_at else None,
    }


def _resolve_evidence_chunks(
    session: Session, knowledge_base_id: str, page: WikiPage
) -> list[dict[str, Any]]:
    chunk_ids: list[str] = list(dict.fromkeys([
        *[
            ref["chunk_id"]
            for ref in (page.evidence_refs or [])
            if isinstance(ref, dict) and isinstance(ref.get("chunk_id"), str)
        ],
        *[cid for cid in (page.chunk_refs or []) if isinstance(cid, str) and cid],
    ]))
    if not chunk_ids:
        return []
    rows = session.execute(
        select(KnowledgeChunk, KnowledgeSource.filename)
        .join(KnowledgeSource, KnowledgeChunk.source_id == KnowledgeSource.id)
        .where(
            KnowledgeSource.knowledge_base_id == knowledge_base_id,
            KnowledgeSource.status != "deleted",
            KnowledgeChunk.id.in_(chunk_ids),
        )
    ).all()
    by_id = {c.id: (c, fn) for c, fn in rows}
    resolved: list[dict[str, Any]] = []
    for cid in chunk_ids:
        if cid in by_id:
            c, fn = by_id[cid]
            resolved.append(
                {
                    "chunk_id": c.id,
                    "source_id": c.source_id,
                    "filename": fn,
                    "page": c.page,
                    "content": c.content,
                }
            )
    return resolved


def _serialize_detail(session: Session, kb_id: str, page: WikiPage) -> dict[str, Any]:
    return {
        **_serialize_summary(page),
        "content": page.content,
        "evidence_chunks": _resolve_evidence_chunks(session, kb_id, page),
    }


@router.get("/pages")
def list_wiki_pages(
    knowledge_base_id: str,
    page_type: str | None = Query(default=None),
    folder_id: str | None = Query(default=None),
    status: str | None = Query(default=None),
    q: str | None = Query(default=None, max_length=120),
    limit: int = Query(default=100, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
):
    stmt = select(WikiPage).where(WikiPage.knowledge_base_id == knowledge_base_id)
    if page_type:
        stmt = stmt.where(WikiPage.page_type == page_type)
    if folder_id:
        stmt = stmt.where(WikiPage.folder_id == folder_id)
    if status:
        stmt = stmt.where(WikiPage.status == status)
    if q and q.strip():
        stmt = stmt.where(WikiPage.title.contains(q.strip(), autoescape=True))
    pages = list(
        session.scalars(
            stmt.order_by(WikiPage.page_type, WikiPage.title).offset(offset).limit(limit)
        ).all()
    )
    return [_serialize_summary(p) for p in pages]


@router.get("/pages/by-slug")
def get_wiki_page_by_slug(
    knowledge_base_id: str,
    slug: str = Query(min_length=1, max_length=255),
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
):
    page = session.scalar(
        select(WikiPage).where(
            WikiPage.knowledge_base_id == knowledge_base_id,
            WikiPage.slug == slug.strip(),
        )
    )
    if page is None:
        raise HTTPException(status_code=404, detail="Wiki 页面不存在")
    return _serialize_detail(session, knowledge_base_id, page)


@router.get("/pages/{page_id}")
def get_wiki_page_by_id(
    knowledge_base_id: str,
    page_id: str,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
):
    page = session.scalar(
        select(WikiPage).where(
            WikiPage.id == page_id,
            WikiPage.knowledge_base_id == knowledge_base_id,
        )
    )
    if page is None:
        raise HTTPException(status_code=404, detail="Wiki 页面不存在")
    return _serialize_detail(session, knowledge_base_id, page)


@router.post("/pages", status_code=201)
def create_wiki_page_endpoint(
    knowledge_base_id: str,
    payload: CreateWikiPageRequest,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor)),
):
    slug = (payload.slug or "").strip() or _slugify(payload.title, prefix=payload.page_type)
    cat_path: list[str] = []
    if payload.folder_id:
        folder = session.scalar(
            select(WikiFolder).where(
                WikiFolder.id == payload.folder_id,
                WikiFolder.knowledge_base_id == knowledge_base_id,
            )
        )
        if folder is None:
            raise HTTPException(status_code=404, detail="目录不存在")
        cat_path = compute_folder_category_path(
            session, knowledge_base_id=knowledge_base_id, folder_id=folder.id
        )
    page = WikiPage(
        knowledge_base_id=knowledge_base_id,
        slug=slug,
        title=payload.title.strip(),
        page_type=payload.page_type,
        summary=payload.summary.strip(),
        content=payload.content,
        version=1,
        folder_id=payload.folder_id,
        category_path=cat_path,
        wiki_path="/".join([*cat_path, payload.title.strip()]),
        aliases=[a.strip() for a in payload.aliases if a.strip()],
        status="draft",
        human_edited=True,
        last_edit_source="user",
    )
    session.add(page)
    try:
        session.flush()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status_code=409, detail="同 slug Wiki 页面已存在") from None
    rebuild_kb_in_links(session, knowledge_base_id)
    session.commit()
    session.refresh(page)
    return _serialize_detail(session, knowledge_base_id, page)


@router.put("/pages/{page_id}")
def update_wiki_page_endpoint(
    knowledge_base_id: str,
    page_id: str,
    payload: UpdateWikiPageRequest,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor)),
):
    try:
        page = edit_page(
            session,
            page_id=page_id,
            knowledge_base_id=knowledge_base_id,
            expected_version=payload.expected_version,
            title=payload.title,
            summary=payload.summary,
            content=payload.content,
            aliases=payload.aliases,
            is_human=True,
        )
        rebuild_kb_in_links(session, knowledge_base_id)
        session.commit()
        session.refresh(page)
        return _serialize_detail(session, knowledge_base_id, page)
    except WikiConflictError:
        session.rollback()
        raise HTTPException(status_code=409, detail="Wiki 版本冲突") from None
    except ValueError as exc:
        session.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except LookupError:
        session.rollback()
        raise HTTPException(status_code=404, detail="Wiki 页面不存在") from None


@router.post("/pages/{page_id}/publish")
def publish_wiki_page_endpoint(
    knowledge_base_id: str,
    page_id: str,
    payload: VersionExpectationRequest,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor)),
):
    try:
        page = publish_page(
            session,
            page_id=page_id,
            knowledge_base_id=knowledge_base_id,
            expected_version=payload.expected_version,
        )
        session.commit()
        return _serialize_detail(session, knowledge_base_id, page)
    except WikiConflictError:
        session.rollback()
        raise HTTPException(status_code=409, detail="Wiki 版本冲突") from None
    except LookupError:
        session.rollback()
        raise HTTPException(status_code=404, detail="Wiki 页面不存在") from None


@router.post("/pages/{page_id}/rollback")
def rollback_wiki_page_endpoint(
    knowledge_base_id: str,
    page_id: str,
    payload: RollbackWikiRequest,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor)),
):
    try:
        page = rollback_page(
            session,
            page_id=page_id,
            knowledge_base_id=knowledge_base_id,
            target_version=payload.target_version,
            expected_version=payload.expected_version,
        )
        rebuild_kb_in_links(session, knowledge_base_id)
        session.commit()
        session.refresh(page)
        return _serialize_detail(session, knowledge_base_id, page)
    except WikiConflictError:
        session.rollback()
        raise HTTPException(status_code=409, detail="Wiki 版本冲突") from None
    except LookupError as exc:
        session.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from None


@router.get("/pages/{page_id}/revisions")
def list_wiki_revisions_endpoint(
    knowledge_base_id: str,
    page_id: str,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
):
    try:
        return list_revisions(session, page_id=page_id, knowledge_base_id=knowledge_base_id)
    except LookupError:
        raise HTTPException(status_code=404, detail="Wiki 页面不存在") from None


@router.get("/pages/{page_id}/diff")
def diff_wiki_page_endpoint(
    knowledge_base_id: str,
    page_id: str,
    from_version: int = Query(ge=1),
    to_version: int = Query(ge=1),
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
):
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


@router.delete("/pages/{page_id}")
def delete_wiki_page_endpoint(
    knowledge_base_id: str,
    page_id: str,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor)),
):
    page = session.scalar(
        select(WikiPage).where(
            WikiPage.id == page_id,
            WikiPage.knowledge_base_id == knowledge_base_id,
        )
    )
    if page is None:
        raise HTTPException(status_code=404, detail="Wiki 页面不存在")
    session.delete(page)
    session.flush()
    _finalize_wiki_kb(session, knowledge_base_id)
    session.commit()
    return {"deleted": True, "page_id": page_id}


@router.get("/folders")
def list_wiki_folders_endpoint(
    knowledge_base_id: str,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
):
    folders = list(
        session.scalars(
            select(WikiFolder)
            .where(WikiFolder.knowledge_base_id == knowledge_base_id)
            .order_by(WikiFolder.depth, WikiFolder.name)
        ).all()
    )
    return [
        {
            "id": f.id,
            "parent_id": f.parent_id,
            "name": f.name,
            "slug": f.slug,
            "depth": f.depth,
        }
        for f in folders
    ]


@router.post("/folders", status_code=201)
def create_wiki_folder_endpoint(
    knowledge_base_id: str,
    payload: CreateFolderRequest,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor)),
):
    folder = ensure_folder_chain(
        session,
        knowledge_base_id=knowledge_base_id,
        path_labels=payload.path_labels,
    )
    if folder is None:
        raise HTTPException(status_code=422, detail="目录路径不能为空")
    session.commit()
    return {
        "id": folder.id,
        "parent_id": folder.parent_id,
        "name": folder.name,
        "slug": folder.slug,
        "depth": folder.depth,
    }


@router.put("/move-page")
def move_wiki_page_endpoint(
    knowledge_base_id: str,
    payload: MovePageRequest,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor)),
):
    try:
        page = move_page_to_folder(
            session,
            knowledge_base_id=knowledge_base_id,
            slug=payload.slug.strip(),
            folder_id=payload.folder_id,
        )
        session.commit()
        return _serialize_summary(page)
    except LookupError as exc:
        session.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from None


@router.delete("/folders/{folder_id}")
def delete_wiki_folder_endpoint(
    knowledge_base_id: str,
    folder_id: str,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor)),
):
    folder = session.scalar(
        select(WikiFolder).where(
            WikiFolder.id == folder_id,
            WikiFolder.knowledge_base_id == knowledge_base_id,
        )
    )
    if folder is None:
        raise HTTPException(status_code=404, detail="目录不存在")
    has_children = session.scalar(
        select(WikiFolder.id).where(
            WikiFolder.knowledge_base_id == knowledge_base_id,
            WikiFolder.parent_id == folder_id,
        )
    )
    has_pages = session.scalar(
        select(WikiPage.id).where(
            WikiPage.knowledge_base_id == knowledge_base_id,
            WikiPage.folder_id == folder_id,
        )
    )
    if has_children is not None or has_pages is not None:
        raise HTTPException(status_code=409, detail="目录非空，请先移出子目录或页面")
    session.delete(folder)
    session.commit()
    return {"deleted": True, "folder_id": folder_id}


@router.post("/ingest")
async def ingest_wiki_two_pass_endpoint(
    knowledge_base_id: str,
    payload: WikiIngestRequest,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor)),
    settings: Settings = Depends(get_settings),
):
    kb = session.get(KnowledgeBase, knowledge_base_id)
    if kb is None:
        raise HTTPException(status_code=404, detail="知识库不存在")
    if not settings.deepseek_api_key.strip():
        raise HTTPException(status_code=503, detail="LLM 未配置")
    model = create_model(temperature=0.1, max_tokens=4000, settings=settings)

    async def _invoke(prompt: str) -> str:
        text, _usage = await invoke_text(model, prompt)
        return text

    try:
        summary = await ingest_kb_wiki_two_pass(
            session,
            knowledge_base_id=knowledge_base_id,
            invoke_fn=_invoke,
            source_ids=payload.source_ids,
            granularity=payload.granularity,
            language=payload.language,
        )
        session.commit()
        return {
            "knowledge_base_id": knowledge_base_id,
            "summary_pages": summary.summary_pages,
            "created_pages": summary.created_pages,
            "updated_pages": summary.updated_pages,
            "deferred_pages": summary.deferred_pages,
            "folders_assigned": summary.folders_assigned,
            "linkified_pages": summary.linkified_pages,
        }
    except WikiShrinkGuardError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except Exception:
        logger.exception("Two-pass wiki ingest failed kb=%s", knowledge_base_id)
        session.rollback()
        raise HTTPException(status_code=500, detail="Wiki 两阶段构建失败") from None


@router.get("/lint")
def lint_wiki_endpoint(
    knowledge_base_id: str,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
):
    return compute_wiki_health(session, knowledge_base_id)


@router.post("/lint/fix")
def repair_wiki_links_endpoint(
    knowledge_base_id: str,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor)),
):
    linkified = _finalize_wiki_kb(session, knowledge_base_id)
    prune_empty_folders(session, knowledge_base_id)
    session.commit()
    return {
        "linkified_pages": linkified,
        "health": compute_wiki_health(session, knowledge_base_id),
    }


@router.get("/graph")
def get_wiki_graph_endpoint(
    knowledge_base_id: str,
    mode: str = Query(default="overview"),
    center: str = Query(default=""),
    depth: int = Query(default=2, ge=1, le=3),
    types: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=300),
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
):
    type_list = [t.strip() for t in types.split(",") if t.strip()] if types else None
    try:
        return build_wiki_graph(
            session,
            knowledge_base_id=knowledge_base_id,
            mode=mode.strip() or "overview",
            center=center.strip(),
            depth=depth,
            types=type_list,
            limit=limit,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
