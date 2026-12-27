"""Auto-Wiki 知识维基引擎统一 REST API（/api/knowledge-bases/{knowledge_base_id}/wiki/*）。"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from backend.app.config import Settings, get_settings
from backend.app.security import require_kb_role
from backend.app.services.jobs import (
    JobProgressReporter,
    attach_celery_task_id,
    create_kb_job,
    find_active_kb_job,
    serialize_kb_job,
)
from backend.app.services.wiki import (
    WikiBusyError,
    WikiConflictError,
    WikiShrinkGuardError,
    build_wiki_graph,
    build_wiki_llm,
    compute_wiki_health,
    create_page,
    delete_folder,
    delete_page,
    diff_revisions,
    edit_page,
    ensure_folder_chain,
    get_wiki_config,
    ingest_kb_wiki,
    is_wiki_enabled_for_kb,
    list_folders,
    list_revisions,
    load_pages_evidence_refs,
    move_page_to_folder,
    publish_page,
    rebuild_kb_links,
    repair_wiki_links,
    rollback_page,
    serialize_folder,
    serialize_page_detail,
    serialize_page_summary,
    sync_kb_wiki_task,
)
from backend.db.knowledge_models import KbRole, KnowledgeBase
from backend.db.models import User
from backend.db.session import get_db
from backend.db.wiki_models import WikiPage

router = APIRouter(prefix="/knowledge-bases/{knowledge_base_id}/wiki", tags=["wiki"])


class WikiConfigUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    wiki_enabled: bool
    wiki_granularity: Literal["concise", "standard", "deep"] = "standard"
    wiki_language: str = Field(default="zh-CN", min_length=2, max_length=32)
    wiki_auto_sync: bool = True


class WikiPageCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=512)
    content: str = Field(min_length=1)
    slug: str | None = Field(default=None, max_length=255)
    page_type: Literal["entity", "concept", "summary", "index", "synthesis", "comparison"] = (
        "concept"
    )
    summary: str = Field(default="", max_length=1000)
    folder_id: str | None = Field(default=None, max_length=36)
    aliases: list[str] = Field(default_factory=list, max_length=20)
    status: Literal["draft", "published"] = "draft"
    chunk_ids: list[str] = Field(default_factory=list, max_length=50)


class WikiPageUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    title: str = Field(min_length=1, max_length=512)
    content: str = Field(min_length=1)
    summary: str | None = Field(default=None, max_length=1000)
    aliases: list[str] | None = Field(default=None, max_length=20)
    status: Literal["draft", "published", "stale"] | None = None


class WikiVersionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)


class WikiRollbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    target_version: int = Field(ge=1)


class WikiFolderCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path_labels: list[str] = Field(min_length=1, max_length=3)


class WikiMovePageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slug: str = Field(min_length=1, max_length=255)
    folder_id: str | None = Field(default=None, max_length=36)


class WikiIngestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirm_model_costs: bool = False
    source_ids: list[str] | None = None
    granularity: Literal["concise", "standard", "deep"] | None = None
    language: str | None = Field(default=None, max_length=32)
    refresh_stale_only: bool = False
    async_process: bool = False


def _get_kb_or_404(session: Session, knowledge_base_id: str) -> KnowledgeBase:
    kb = session.get(KnowledgeBase, knowledge_base_id)
    if kb is None:
        raise HTTPException(status_code=404, detail="知识库不存在")
    return kb


@router.get("/config")
def get_wiki_config_endpoint(
    knowledge_base_id: str,
    _: Annotated[
        User,
        Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
    ],
    session: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, Any]:
    kb = _get_kb_or_404(session, knowledge_base_id)
    return get_wiki_config(kb, settings)


@router.put("/config")
def update_wiki_config_endpoint(
    knowledge_base_id: str,
    body: WikiConfigUpdate,
    _: Annotated[User, Depends(require_kb_role(KbRole.owner, KbRole.editor))],
    session: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, Any]:
    kb = _get_kb_or_404(session, knowledge_base_id)
    cfg = dict(kb.retrieval_config or {})
    cfg.update(
        {
            "wiki_enabled": body.wiki_enabled,
            "wiki_granularity": body.wiki_granularity,
            "wiki_language": body.wiki_language.strip() or "zh-CN",
            "wiki_auto_sync": body.wiki_auto_sync,
        }
    )
    kb.retrieval_config = cfg
    session.commit()
    return get_wiki_config(kb, settings)


@router.get("/pages")
def list_wiki_pages_endpoint(
    knowledge_base_id: str,
    _: Annotated[
        User,
        Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
    ],
    session: Annotated[Session, Depends(get_db)],
    folder_id: str | None = Query(default=None),
    page_type: str | None = Query(default=None),
    status: str | None = Query(default=None),
    q: str | None = Query(default=None, max_length=200),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    _get_kb_or_404(session, knowledge_base_id)
    stmt = select(WikiPage).where(WikiPage.knowledge_base_id == knowledge_base_id)
    if folder_id is not None:
        stmt = stmt.where(WikiPage.folder_id == folder_id)
    if page_type:
        stmt = stmt.where(WikiPage.page_type == page_type)
    if status:
        stmt = stmt.where(WikiPage.status == status)
    if q and q.strip():
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                WikiPage.slug.ilike(pattern),
                WikiPage.title.ilike(pattern),
                WikiPage.summary.ilike(pattern),
            )
        )

    all_matched = list(
        session.scalars(stmt.order_by(WikiPage.updated_at.desc(), WikiPage.title.asc())).all()
    )
    total = len(all_matched)
    page_slice = all_matched[offset : offset + limit]
    refs_map = load_pages_evidence_refs(session, page_ids=[p.id for p in page_slice])

    items = []
    for p in page_slice:
        s_refs, c_refs, e_refs = refs_map.get(p.id, ([], [], []))
        items.append(
            serialize_page_summary(
                p,
                source_refs=s_refs,
                chunk_refs=c_refs,
                evidence_refs=e_refs,
            )
        )
    return {"items": items, "total": total}


@router.get("/pages/by-slug")
def get_wiki_page_by_slug_endpoint(
    knowledge_base_id: str,
    slug: Annotated[str, Query(min_length=1, max_length=255)],
    _: Annotated[
        User,
        Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
    ],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, Any]:
    _get_kb_or_404(session, knowledge_base_id)
    page = session.scalar(
        select(WikiPage).where(
            WikiPage.knowledge_base_id == knowledge_base_id,
            WikiPage.slug == slug.strip(),
        )
    )
    if page is None:
        raise HTTPException(status_code=404, detail="Wiki 页面不存在")
    return serialize_page_detail(session, page)


@router.get("/pages/{page_id}")
def get_wiki_page_endpoint(
    knowledge_base_id: str,
    page_id: str,
    _: Annotated[
        User,
        Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
    ],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, Any]:
    _get_kb_or_404(session, knowledge_base_id)
    page = session.scalar(
        select(WikiPage).where(
            WikiPage.knowledge_base_id == knowledge_base_id,
            WikiPage.id == page_id,
        )
    )
    if page is None:
        raise HTTPException(status_code=404, detail="Wiki 页面不存在")
    return serialize_page_detail(session, page)


@router.post("/pages", status_code=201)
def create_wiki_page_endpoint(
    knowledge_base_id: str,
    body: WikiPageCreateRequest,
    _: Annotated[User, Depends(require_kb_role(KbRole.owner, KbRole.editor))],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, Any]:
    _get_kb_or_404(session, knowledge_base_id)
    try:
        page = create_page(
            session,
            knowledge_base_id=knowledge_base_id,
            title=body.title,
            content=body.content,
            slug=body.slug,
            page_type=body.page_type,
            summary=body.summary,
            folder_id=body.folder_id,
            aliases=body.aliases,
            edit_source="human",
            status=body.status,
            chunk_ids=body.chunk_ids,
        )
    except WikiConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    rebuild_kb_links(session, knowledge_base_id=knowledge_base_id, apply_linkify=False)
    session.commit()
    session.refresh(page)
    return serialize_page_detail(session, page)


@router.put("/pages/{page_id}")
def update_wiki_page_endpoint(
    knowledge_base_id: str,
    page_id: str,
    body: WikiPageUpdateRequest,
    _: Annotated[User, Depends(require_kb_role(KbRole.owner, KbRole.editor))],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, Any]:
    _get_kb_or_404(session, knowledge_base_id)
    try:
        page = edit_page(
            session,
            knowledge_base_id=knowledge_base_id,
            page_id=page_id,
            expected_version=body.expected_version,
            title=body.title,
            content=body.content,
            summary=body.summary,
            aliases=body.aliases,
            edit_source="human",
            status=body.status,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except WikiConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except WikiShrinkGuardError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    rebuild_kb_links(session, knowledge_base_id=knowledge_base_id, apply_linkify=False)
    session.commit()
    session.refresh(page)
    return serialize_page_detail(session, page)


@router.post("/pages/{page_id}/publish")
def publish_wiki_page_endpoint(
    knowledge_base_id: str,
    page_id: str,
    body: WikiVersionRequest,
    _: Annotated[User, Depends(require_kb_role(KbRole.owner, KbRole.editor))],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, Any]:
    _get_kb_or_404(session, knowledge_base_id)
    try:
        page = publish_page(
            session,
            knowledge_base_id=knowledge_base_id,
            page_id=page_id,
            expected_version=body.expected_version,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except WikiConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    session.commit()
    session.refresh(page)
    return serialize_page_detail(session, page)


@router.post("/pages/{page_id}/rollback")
def rollback_wiki_page_endpoint(
    knowledge_base_id: str,
    page_id: str,
    body: WikiRollbackRequest,
    _: Annotated[User, Depends(require_kb_role(KbRole.owner, KbRole.editor))],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, Any]:
    _get_kb_or_404(session, knowledge_base_id)
    try:
        page = rollback_page(
            session,
            knowledge_base_id=knowledge_base_id,
            page_id=page_id,
            expected_version=body.expected_version,
            target_version=body.target_version,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except WikiConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    rebuild_kb_links(session, knowledge_base_id=knowledge_base_id, apply_linkify=False)
    session.commit()
    session.refresh(page)
    return serialize_page_detail(session, page)


@router.delete("/pages/{page_id}")
def delete_wiki_page_endpoint(
    knowledge_base_id: str,
    page_id: str,
    _: Annotated[User, Depends(require_kb_role(KbRole.owner, KbRole.editor))],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, bool]:
    _get_kb_or_404(session, knowledge_base_id)
    deleted = delete_page(session, knowledge_base_id=knowledge_base_id, page_id=page_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Wiki 页面不存在")
    rebuild_kb_links(session, knowledge_base_id=knowledge_base_id, apply_linkify=False)
    session.commit()
    return {"deleted": True}


@router.get("/pages/{page_id}/revisions")
def list_wiki_revisions_endpoint(
    knowledge_base_id: str,
    page_id: str,
    _: Annotated[
        User,
        Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
    ],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, Any]:
    _get_kb_or_404(session, knowledge_base_id)
    page = session.scalar(
        select(WikiPage).where(
            WikiPage.knowledge_base_id == knowledge_base_id,
            WikiPage.id == page_id,
        )
    )
    if page is None:
        raise HTTPException(status_code=404, detail="Wiki 页面不存在")
    revs = list_revisions(session, knowledge_base_id=knowledge_base_id, page_id=page_id)
    return {
        "items": [
            {
                "version": r.version,
                "title": r.title,
                "page_type": r.page_type,
                "summary": r.summary,
                "edit_source": r.edit_source,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in revs
        ]
    }


@router.get("/pages/{page_id}/diff")
def diff_wiki_revisions_endpoint(
    knowledge_base_id: str,
    page_id: str,
    from_version: Annotated[int, Query(ge=1)],
    to_version: Annotated[int, Query(ge=1)],
    _: Annotated[
        User,
        Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
    ],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, Any]:
    _get_kb_or_404(session, knowledge_base_id)
    try:
        diff_text = diff_revisions(
            session,
            knowledge_base_id=knowledge_base_id,
            page_id=page_id,
            from_version=from_version,
            to_version=to_version,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "from_version": from_version,
        "to_version": to_version,
        "diff": diff_text,
    }


@router.get("/folders")
def list_wiki_folders_endpoint(
    knowledge_base_id: str,
    _: Annotated[
        User,
        Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
    ],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, Any]:
    _get_kb_or_404(session, knowledge_base_id)
    folders = list_folders(session, knowledge_base_id=knowledge_base_id)
    return {"items": [serialize_folder(f) for f in folders]}


@router.post("/folders", status_code=201)
def create_wiki_folder_endpoint(
    knowledge_base_id: str,
    body: WikiFolderCreateRequest,
    _: Annotated[User, Depends(require_kb_role(KbRole.owner, KbRole.editor))],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, Any]:
    _get_kb_or_404(session, knowledge_base_id)
    try:
        folder = ensure_folder_chain(
            session,
            knowledge_base_id=knowledge_base_id,
            path_labels=body.path_labels,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    session.commit()
    session.refresh(folder)
    return serialize_folder(folder)


@router.put("/move-page")
def move_wiki_page_endpoint(
    knowledge_base_id: str,
    body: WikiMovePageRequest,
    _: Annotated[User, Depends(require_kb_role(KbRole.owner, KbRole.editor))],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, Any]:
    _get_kb_or_404(session, knowledge_base_id)
    try:
        page = move_page_to_folder(
            session,
            knowledge_base_id=knowledge_base_id,
            slug=body.slug,
            folder_id=body.folder_id,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    session.commit()
    session.refresh(page)
    return serialize_page_summary(page)


@router.delete("/folders/{folder_id}")
def delete_wiki_folder_endpoint(
    knowledge_base_id: str,
    folder_id: str,
    _: Annotated[User, Depends(require_kb_role(KbRole.owner, KbRole.editor))],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, bool]:
    _get_kb_or_404(session, knowledge_base_id)
    deleted = delete_folder(session, knowledge_base_id=knowledge_base_id, folder_id=folder_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Wiki 目录不存在")
    session.commit()
    return {"deleted": True}


@router.post("/ingest")
def ingest_wiki_endpoint(
    knowledge_base_id: str,
    body: WikiIngestRequest,
    user: Annotated[User, Depends(require_kb_role(KbRole.owner, KbRole.editor))],
    session: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, Any]:
    kb = _get_kb_or_404(session, knowledge_base_id)
    if not body.confirm_model_costs:
        raise HTTPException(
            status_code=400,
            detail="手动触发 Auto-Wiki 生成需确认 confirm_model_costs=true",
        )
    if not is_wiki_enabled_for_kb(kb, settings):
        raise HTTPException(
            status_code=400,
            detail="当前知识库未开启 Auto-Wiki，请先在设置中启用 wiki_enabled",
        )

    cfg = get_wiki_config(kb, settings)
    if body.async_process:
        active = find_active_kb_job(
            session,
            knowledge_base_id=knowledge_base_id,
            job_type="wiki_ingest",
        )
        if active is not None:
            return {
                "status": "running",
                "already_running": True,
                "task_id": active.celery_task_id,
                "job_id": active.id,
                "job": serialize_kb_job(active),
            }
        single_source_id = (
            body.source_ids[0] if body.source_ids and len(body.source_ids) == 1 else None
        )
        job = create_kb_job(
            session,
            knowledge_base_id=knowledge_base_id,
            source_id=single_source_id,
            job_type="wiki_ingest",
            stage="queued",
            message=(
                "已加入 Auto-Wiki 增量刷新队列…"
                if body.refresh_stale_only
                else "已加入 Auto-Wiki 全量生成队列…"
            ),
            created_by=user.id,
        )
        session.commit()
        try:
            task = sync_kb_wiki_task.delay(
                knowledge_base_id,
                single_source_id,
                body.refresh_stale_only,
                job.id,
            )
            task_id = getattr(task, "id", None)
            attach_celery_task_id(session, job.id, task_id)
            session.refresh(job)
            return {
                "status": "queued",
                "task_id": task_id,
                "job_id": job.id,
                "job": serialize_kb_job(job),
            }
        except Exception as exc:
            JobProgressReporter(job.id).fail(str(exc), message="异步队列不可用")
            raise HTTPException(status_code=503, detail=f"异步队列不可用: {exc}") from exc

    llm = build_wiki_llm(settings)
    try:
        stats = ingest_kb_wiki(
            session,
            knowledge_base_id=knowledge_base_id,
            llm=llm,
            source_ids=body.source_ids,
            granularity=body.granularity or cfg["wiki_granularity"],
            language=body.language or cfg["wiki_language"],
            refresh_stale_only=body.refresh_stale_only,
            concurrency=int(getattr(settings, "wiki_concurrency", 1)),
            commit_per_page=True,
        )
    except WikiBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    session.commit()
    return {"status": "completed", **stats.to_dict()}


@router.get("/lint")
def lint_wiki_endpoint(
    knowledge_base_id: str,
    _: Annotated[
        User,
        Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
    ],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, Any]:
    _get_kb_or_404(session, knowledge_base_id)
    return compute_wiki_health(session, knowledge_base_id=knowledge_base_id)


@router.post("/lint/fix")
def repair_wiki_endpoint(
    knowledge_base_id: str,
    _: Annotated[User, Depends(require_kb_role(KbRole.owner, KbRole.editor))],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, Any]:
    _get_kb_or_404(session, knowledge_base_id)
    removed, health = repair_wiki_links(session, knowledge_base_id=knowledge_base_id)
    session.commit()
    return {"removed_links": removed, "health": health}


@router.get("/graph")
def graph_wiki_endpoint(
    knowledge_base_id: str,
    _: Annotated[
        User,
        Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
    ],
    session: Annotated[Session, Depends(get_db)],
    mode: Literal["full", "local"] = Query(default="full"),
    center: str | None = Query(default=None, max_length=255),
    depth: int = Query(default=2, ge=1, le=3),
    limit: int = Query(default=80, ge=1, le=200),
) -> dict[str, Any]:
    _get_kb_or_404(session, knowledge_base_id)
    return build_wiki_graph(
        session,
        knowledge_base_id=knowledge_base_id,
        mode=mode,
        center=center,
        depth=depth,
        limit=limit,
    )
