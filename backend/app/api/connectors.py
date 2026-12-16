"""外部数据源 Connectors REST API（挂载于 /api/knowledge-bases/{kb_id}/connectors）。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from backend.app.config import Settings, get_settings
from backend.app.security import require_kb_role
from backend.app.services.connectors import (
    ConnectorBusyError,
    ConnectorCryptoError,
    ConnectorSecurityError,
    ConnectorUnsupportedError,
    build_connector_provider,
    connector_lock,
    decrypt_secrets,
    encrypt_secrets,
    mask_secrets,
    merge_secrets_update,
    sync_connector,
    sync_connector_task,
    validate_connector_config,
    validate_cron_expr,
)
from backend.app.services.kb_pipeline import (
    SourceBusyError,
    SourceDeletionError,
    delete_kb_source,
)
from backend.db.connector_models import ConnectorSyncJob, DataSourceConnector
from backend.db.knowledge_models import KbRole, KnowledgeSource
from backend.db.models import User
from backend.db.session import get_db

router = APIRouter(
    prefix="/knowledge-bases/{knowledge_base_id}/connectors",
    tags=["connectors"],
)


class ConnectorCreateRequest(BaseModel):
    connector_type: str = Field(min_length=1, max_length=32)
    name: str = Field(min_length=1, max_length=120)
    config: dict[str, Any] = Field(default_factory=dict)
    secrets: dict[str, Any] = Field(default_factory=dict)
    cron_expr: str | None = Field(default=None, max_length=64)
    enabled: bool = True


class ConnectorUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    config: dict[str, Any] | None = None
    secrets: dict[str, Any] | None = None
    clear_secrets: list[str] = Field(default_factory=list)
    cron_expr: str | None = Field(default=None, max_length=64)
    enabled: bool | None = None


def _serialize_connector(
    connector: DataSourceConnector,
    *,
    settings: Settings,
) -> dict[str, Any]:
    try:
        plain_secrets = decrypt_secrets(connector.secrets_encrypted, settings=settings)
    except ConnectorCryptoError:
        plain_secrets = {}
    masked = mask_secrets(plain_secrets)
    return {
        "id": connector.id,
        "knowledge_base_id": connector.knowledge_base_id,
        "connector_type": connector.connector_type,
        "name": connector.name,
        "config": dict(connector.config_json or {}),
        "secret_keys": sorted(masked.keys()),
        "secrets_masked": masked,
        "cursor_state": dict(connector.cursor_state or {}),
        "cron_expr": connector.cron_expr,
        "enabled": bool(connector.enabled),
        "last_sync_at": connector.last_sync_at.isoformat() if connector.last_sync_at else None,
        "last_sync_status": connector.last_sync_status,
        "last_error": connector.last_error,
        "created_at": connector.created_at.isoformat() if connector.created_at else None,
        "updated_at": connector.updated_at.isoformat() if connector.updated_at else None,
    }


def _serialize_sync_job(job: ConnectorSyncJob) -> dict[str, Any]:
    return {
        "id": job.id,
        "knowledge_base_id": job.knowledge_base_id,
        "connector_id": job.connector_id,
        "trigger_type": job.trigger_type,
        "triggered_by": job.triggered_by,
        "status": job.status,
        "scanned_count": int(job.scanned_count or 0),
        "added_count": int(job.added_count or 0),
        "updated_count": int(job.updated_count or 0),
        "skipped_count": int(job.skipped_count or 0),
        "deleted_count": int(job.deleted_count or 0),
        "failed_count": int(job.failed_count or 0),
        "cursor_before": job.cursor_before,
        "cursor_after": job.cursor_after,
        "error_message": job.error_message,
        "item_errors": list(job.item_errors or []),
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
        "created_at": job.created_at.isoformat() if job.created_at else None,
    }


def _get_connector_or_404(
    session: Session,
    *,
    knowledge_base_id: str,
    connector_id: str,
) -> DataSourceConnector:
    connector = session.scalar(
        select(DataSourceConnector).where(
            DataSourceConnector.id == connector_id,
            DataSourceConnector.knowledge_base_id == knowledge_base_id,
        )
    )
    if connector is None:
        raise HTTPException(status_code=404, detail="连接器不存在")
    return connector


@router.get("")
def list_connectors(
    knowledge_base_id: str,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
    settings: Settings = Depends(get_settings),
):
    rows = session.scalars(
        select(DataSourceConnector)
        .where(DataSourceConnector.knowledge_base_id == knowledge_base_id)
        .order_by(DataSourceConnector.created_at.desc())
    ).all()
    return [_serialize_connector(row, settings=settings) for row in rows]


@router.post("", status_code=201)
def create_connector(
    knowledge_base_id: str,
    payload: ConnectorCreateRequest,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor)),
    settings: Settings = Depends(get_settings),
):
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="连接器名称不能为空")
    ctype = payload.connector_type.strip().lower()
    try:
        normalized_cfg = validate_connector_config(
            ctype,
            payload.config,
            payload.secrets,
            settings=settings,
        )
    except ConnectorUnsupportedError as exc:
        raise HTTPException(status_code=501, detail=str(exc)) from None
    except (ConnectorSecurityError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None

    cron_expr: str | None = None
    if payload.cron_expr and payload.cron_expr.strip():
        try:
            cron_expr = validate_cron_expr(payload.cron_expr)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None

    encrypted = encrypt_secrets(payload.secrets, settings=settings)
    connector = DataSourceConnector(
        knowledge_base_id=knowledge_base_id,
        connector_type=ctype,
        name=name,
        config_json=normalized_cfg,
        secrets_encrypted=encrypted,
        cursor_state={},
        cron_expr=cron_expr,
        enabled=payload.enabled,
    )
    session.add(connector)
    session.commit()
    session.refresh(connector)
    return _serialize_connector(connector, settings=settings)


@router.get("/{connector_id}")
def get_connector(
    knowledge_base_id: str,
    connector_id: str,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
    settings: Settings = Depends(get_settings),
):
    connector = _get_connector_or_404(
        session, knowledge_base_id=knowledge_base_id, connector_id=connector_id
    )
    return _serialize_connector(connector, settings=settings)


@router.patch("/{connector_id}")
def update_connector(
    knowledge_base_id: str,
    connector_id: str,
    payload: ConnectorUpdateRequest,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor)),
    settings: Settings = Depends(get_settings),
):
    connector = _get_connector_or_404(
        session, knowledge_base_id=knowledge_base_id, connector_id=connector_id
    )
    try:
        existing_secrets = decrypt_secrets(connector.secrets_encrypted, settings=settings)
    except ConnectorCryptoError:
        existing_secrets = {}

    merged_secrets = merge_secrets_update(
        existing_secrets,
        payload.secrets,
        clear_keys=payload.clear_secrets,
    )
    next_cfg = (
        payload.config if payload.config is not None else dict(connector.config_json or {})
    )
    try:
        normalized_cfg = validate_connector_config(
            connector.connector_type,
            next_cfg,
            merged_secrets,
            settings=settings,
        )
    except ConnectorUnsupportedError as exc:
        raise HTTPException(status_code=501, detail=str(exc)) from None
    except (ConnectorSecurityError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None

    if payload.name is not None:
        cleaned_name = payload.name.strip()
        if not cleaned_name:
            raise HTTPException(status_code=422, detail="连接器名称不能为空")
        connector.name = cleaned_name
    if payload.config is not None:
        connector.config_json = normalized_cfg
    if payload.secrets is not None or payload.clear_secrets:
        connector.secrets_encrypted = encrypt_secrets(merged_secrets, settings=settings)
    if payload.cron_expr is not None:
        raw_cron = payload.cron_expr.strip()
        if not raw_cron:
            connector.cron_expr = None
        else:
            try:
                connector.cron_expr = validate_cron_expr(raw_cron)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from None
    if payload.enabled is not None:
        connector.enabled = payload.enabled

    session.commit()
    session.refresh(connector)
    return _serialize_connector(connector, settings=settings)


@router.delete("/{connector_id}", status_code=204)
def delete_connector(
    knowledge_base_id: str,
    connector_id: str,
    delete_sources: bool = Query(default=False),
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor)),
    settings: Settings = Depends(get_settings),
):
    connector = _get_connector_or_404(
        session, knowledge_base_id=knowledge_base_id, connector_id=connector_id
    )
    try:
        with connector_lock(session, connector.id):
            sources = list(
                session.scalars(
                    select(KnowledgeSource).where(
                        KnowledgeSource.knowledge_base_id == knowledge_base_id,
                        KnowledgeSource.connector_id == connector.id,
                    )
                ).all()
            )
            if delete_sources:
                for src in sources:
                    delete_kb_source(
                        session,
                        knowledge_base_id=knowledge_base_id,
                        source_id=src.id,
                        settings=settings,
                    )
            else:
                for src in sources:
                    src.connector_id = None
                    src.external_id = None
                    src.source_type = "upload"
            session.execute(
                delete(ConnectorSyncJob).where(ConnectorSyncJob.connector_id == connector.id)
            )
            session.delete(connector)
            session.commit()
    except (ConnectorBusyError, SourceBusyError) as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except SourceDeletionError as exc:
        session.rollback()
        raise HTTPException(status_code=502, detail=str(exc)) from None


@router.post("/{connector_id}/sync")
def trigger_connector_sync(
    knowledge_base_id: str,
    connector_id: str,
    async_process: bool = Query(default=False),
    session: Session = Depends(get_db),
    user: User = Depends(require_kb_role(KbRole.owner, KbRole.editor)),
    settings: Settings = Depends(get_settings),
):
    connector = _get_connector_or_404(
        session, knowledge_base_id=knowledge_base_id, connector_id=connector_id
    )
    if not connector.enabled:
        raise HTTPException(status_code=400, detail="连接器已禁用，请先启用后再触发同步")

    if async_process:
        job = ConnectorSyncJob(
            knowledge_base_id=knowledge_base_id,
            connector_id=connector.id,
            trigger_type="async",
            triggered_by=user.id,
            status="pending",
            cursor_before=dict(connector.cursor_state or {}),
        )
        session.add(job)
        session.commit()
        session.refresh(job)
        try:
            sync_connector_task.delay(knowledge_base_id, connector.id, job.id)
        except Exception as exc:
            job.status = "failed"
            job.error_message = f"异步任务投递失败: {exc}"[:500]
            job.finished_at = datetime.now(UTC)
            session.commit()
            raise HTTPException(status_code=503, detail="异步任务队列不可用，请稍后重试") from None
        return _serialize_sync_job(job)

    try:
        secrets = decrypt_secrets(connector.secrets_encrypted, settings=settings)
        provider = build_connector_provider(
            connector.connector_type,
            config=connector.config_json or {},
            secrets=secrets,
            settings=settings,
        )
        job = sync_connector(
            session,
            connector=connector,
            provider=provider,
            settings=settings,
            trigger_type="manual",
            triggered_by=user.id,
        )
        return _serialize_sync_job(job)
    except ConnectorBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except ConnectorUnsupportedError as exc:
        raise HTTPException(status_code=501, detail=str(exc)) from None
    except (ConnectorSecurityError, ConnectorCryptoError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


@router.get("/{connector_id}/jobs")
def list_connector_jobs(
    knowledge_base_id: str,
    connector_id: str,
    limit: int = Query(default=20, ge=1, le=100),
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
):
    _get_connector_or_404(
        session, knowledge_base_id=knowledge_base_id, connector_id=connector_id
    )
    rows = session.scalars(
        select(ConnectorSyncJob)
        .where(
            ConnectorSyncJob.knowledge_base_id == knowledge_base_id,
            ConnectorSyncJob.connector_id == connector_id,
        )
        .order_by(ConnectorSyncJob.created_at.desc())
        .limit(limit)
    ).all()
    return [_serialize_sync_job(row) for row in rows]


@router.get("/{connector_id}/jobs/{job_id}")
def get_connector_job(
    knowledge_base_id: str,
    connector_id: str,
    job_id: str,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
):
    _get_connector_or_404(
        session, knowledge_base_id=knowledge_base_id, connector_id=connector_id
    )
    job = session.scalar(
        select(ConnectorSyncJob).where(
            ConnectorSyncJob.id == job_id,
            ConnectorSyncJob.knowledge_base_id == knowledge_base_id,
            ConnectorSyncJob.connector_id == connector_id,
        )
    )
    if job is None:
        raise HTTPException(status_code=404, detail="同步任务记录不存在")
    return _serialize_sync_job(job)
