"""External data-source connector management and sync API."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.config import Settings, get_settings
from backend.app.security import require_kb_role
from backend.app.services.connectors.base import build_connector_from_model, sync_connector
from backend.db.connector_models import DataSourceConnector, SyncJob
from backend.db.knowledge_models import KbRole
from backend.db.models import User
from backend.db.session import get_db

router = APIRouter(prefix="/knowledge-bases/{knowledge_base_id}/connectors", tags=["connectors"])


class CreateConnectorRequest(BaseModel):
    connector_type: str = Field(pattern="^(local_dir|github|rss|feishu|notion)$")
    name: str = Field(min_length=1, max_length=120)
    config: dict[str, Any] = Field(default_factory=dict)
    cron_expr: str | None = Field(default=None, max_length=64)
    enabled: bool = True


@router.post("", status_code=201)
def create_connector(
    knowledge_base_id: str,
    payload: CreateConnectorRequest,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor)),
):
    conn = DataSourceConnector(
        knowledge_base_id=knowledge_base_id,
        connector_type=payload.connector_type,
        name=payload.name.strip(),
        config_json=json.dumps(payload.config, ensure_ascii=False),
        cron_expr=payload.cron_expr,
        enabled=payload.enabled,
    )
    session.add(conn)
    session.commit()
    session.refresh(conn)
    return {
        "id": conn.id,
        "knowledge_base_id": conn.knowledge_base_id,
        "connector_type": conn.connector_type,
        "name": conn.name,
        "enabled": conn.enabled,
    }


@router.get("")
def list_connectors(
    knowledge_base_id: str,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
):
    rows = session.scalars(
        select(DataSourceConnector)
        .where(DataSourceConnector.knowledge_base_id == knowledge_base_id)
        .order_by(DataSourceConnector.created_at.desc())
    ).all()
    return [
        {
            "id": r.id,
            "connector_type": r.connector_type,
            "name": r.name,
            "cron_expr": r.cron_expr,
            "enabled": r.enabled,
        }
        for r in rows
    ]


@router.post("/{connector_id}/sync")
def trigger_sync(
    knowledge_base_id: str,
    connector_id: str,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor)),
    settings: Settings = Depends(get_settings),
):
    conn = session.get(DataSourceConnector, connector_id)
    if conn is None or conn.knowledge_base_id != knowledge_base_id:
        raise HTTPException(status_code=404, detail="连接器不存在")
    try:
        impl = build_connector_from_model(conn)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    job = sync_connector(session, connector=conn, impl=impl, settings=settings)
    session.commit()
    return {
        "job_id": job.id,
        "status": job.status,
        "added_count": job.added_count,
        "updated_count": job.updated_count,
        "deleted_count": job.deleted_count,
        "error_message": job.error_message,
    }


@router.get("/{connector_id}/jobs")
def list_connector_jobs(
    knowledge_base_id: str,
    connector_id: str,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
):
    conn = session.get(DataSourceConnector, connector_id)
    if conn is None or conn.knowledge_base_id != knowledge_base_id:
        raise HTTPException(status_code=404, detail="连接器不存在")
    rows = session.scalars(
        select(SyncJob)
        .where(SyncJob.connector_id == connector_id)
        .order_by(SyncJob.created_at.desc())
        .limit(20)
    ).all()
    return [
        {
            "id": j.id,
            "status": j.status,
            "added_count": j.added_count,
            "updated_count": j.updated_count,
            "deleted_count": j.deleted_count,
            "error_message": j.error_message,
            "created_at": j.created_at.isoformat() if j.created_at else None,
        }
        for j in rows
    ]


@router.delete("/{connector_id}", status_code=204)
def delete_connector(
    knowledge_base_id: str,
    connector_id: str,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor)),
):
    conn = session.get(DataSourceConnector, connector_id)
    if conn is None or conn.knowledge_base_id != knowledge_base_id:
        raise HTTPException(status_code=404, detail="连接器不存在")
    session.delete(conn)
    session.commit()
