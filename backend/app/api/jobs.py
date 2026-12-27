"""知识库统一异步任务进度查询与取消接口（/api/knowledge-bases/{kb_id}/jobs）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from backend.app.security import require_kb_role
from backend.app.services.jobs import (
    get_kb_job,
    list_kb_jobs,
    request_cancel_kb_job,
    serialize_kb_job,
)
from backend.db.knowledge_models import KbRole, KnowledgeBase
from backend.db.models import User
from backend.db.session import get_db

router = APIRouter(prefix="/knowledge-bases/{knowledge_base_id}/jobs", tags=["kb-jobs"])


def _ensure_kb(session: Session, knowledge_base_id: str) -> None:
    if session.get(KnowledgeBase, knowledge_base_id) is None:
        raise HTTPException(status_code=404, detail="知识库不存在")


@router.get("")
def list_jobs_endpoint(
    knowledge_base_id: str,
    active_only: bool = Query(default=False),
    job_type: str | None = Query(default=None, max_length=32),
    limit: int = Query(default=20, ge=1, le=100),
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
):
    _ensure_kb(session, knowledge_base_id)
    items = list_kb_jobs(
        session,
        knowledge_base_id=knowledge_base_id,
        active_only=active_only,
        job_type=(job_type or "").strip() or None,
        limit=limit,
    )
    return {"items": [serialize_kb_job(j) for j in items]}


@router.get("/{job_id}")
def get_job_endpoint(
    knowledge_base_id: str,
    job_id: str,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
):
    _ensure_kb(session, knowledge_base_id)
    job = get_kb_job(session, knowledge_base_id=knowledge_base_id, job_id=job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    return serialize_kb_job(job)


@router.post("/{job_id}/cancel")
def cancel_job_endpoint(
    knowledge_base_id: str,
    job_id: str,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor)),
):
    _ensure_kb(session, knowledge_base_id)
    job = request_cancel_kb_job(session, knowledge_base_id=knowledge_base_id, job_id=job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    session.commit()
    session.refresh(job)
    return serialize_kb_job(job)
