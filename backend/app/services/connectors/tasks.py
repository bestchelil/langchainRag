"""外部数据源 Connectors Celery 异步同步任务。"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from celery import shared_task
from sqlalchemy import select

from backend.app.config import get_settings
from backend.app.services.connectors.cron import cron_matches
from backend.app.services.connectors.crypto import decrypt_secrets
from backend.app.services.connectors.registry import build_connector_provider
from backend.app.services.connectors.sync import ConnectorBusyError, sync_connector
from backend.db.connector_models import ConnectorSyncJob, DataSourceConnector
from backend.db.session import get_session_factory

logger = logging.getLogger(__name__)


@shared_task(bind=True, max_retries=1)
def sync_connector_task(
    self: Any,
    knowledge_base_id: str,
    connector_id: str,
    job_id: str,
) -> dict[str, Any]:
    """Celery 异步执行指定连接器的增量同步任务。"""
    del self
    settings = get_settings()
    with get_session_factory()() as session:
        connector = session.get(DataSourceConnector, connector_id)
        job = session.get(ConnectorSyncJob, job_id)
        if connector is None or connector.knowledge_base_id != knowledge_base_id:
            if job is not None:
                job.status = "failed"
                job.error_message = "连接器不存在或已删除"
                job.finished_at = datetime.now(UTC)
                session.commit()
            return {"connector_id": connector_id, "job_id": job_id, "status": "missing"}

        try:
            secrets = decrypt_secrets(connector.secrets_encrypted, settings=settings)
            provider = build_connector_provider(
                connector.connector_type,
                config=connector.config_json or {},
                secrets=secrets,
                settings=settings,
            )
            finished_job = sync_connector(
                session,
                connector=connector,
                provider=provider,
                settings=settings,
                trigger_type="async",
                existing_job=job,
            )
            return {
                "connector_id": connector_id,
                "job_id": finished_job.id,
                "status": finished_job.status,
                "added_count": finished_job.added_count,
                "updated_count": finished_job.updated_count,
                "deleted_count": finished_job.deleted_count,
                "failed_count": finished_job.failed_count,
            }
        except ConnectorBusyError as exc:
            logger.info("Connector %s sync skipped because busy: %s", connector_id, exc)
            if job is not None and job.status == "pending":
                job.status = "failed"
                job.error_message = str(exc)
                job.finished_at = datetime.now(UTC)
                session.commit()
            return {"connector_id": connector_id, "job_id": job_id, "status": "busy"}
        except Exception as exc:
            logger.warning(
                "Connector sync task failed for kb=%s connector=%s: %s",
                knowledge_base_id,
                connector_id,
                exc,
            )
            now = datetime.now(UTC)
            err_msg = f"{type(exc).__name__}: {exc}"[:500]
            if job is not None:
                job.status = "failed"
                job.error_message = err_msg
                job.finished_at = now
            connector.last_sync_at = now
            connector.last_sync_status = "failed"
            connector.last_error = err_msg
            session.commit()
            return {
                "connector_id": connector_id,
                "job_id": job_id,
                "status": "failed",
                "error": err_msg,
            }


@shared_task(bind=False)
def dispatch_scheduled_connector_syncs(now_iso: str | None = None) -> dict[str, Any]:
    """Celery Beat 分钟级巡检：扫描命中 cron_expr 的启用连接器并投递增量同步任务。"""
    settings = get_settings()
    if not getattr(settings, "connector_schedule_enabled", True):
        return {"status": "disabled", "dispatched": 0}

    now_utc = (
        datetime.fromisoformat(now_iso).astimezone(UTC)
        if now_iso
        else datetime.now(UTC)
    )
    minute_start = now_utc.replace(second=0, microsecond=0)

    dispatched: list[str] = []
    skipped = 0
    with get_session_factory()() as session:
        connectors = list(
            session.scalars(
                select(DataSourceConnector).where(
                    DataSourceConnector.enabled.is_(True),
                    DataSourceConnector.cron_expr.is_not(None),
                )
            ).all()
        )
        for conn in connectors:
            expr = str(conn.cron_expr or "").strip()
            if not expr:
                continue
            try:
                if not cron_matches(expr, now_utc):
                    skipped += 1
                    continue
            except ValueError:
                logger.warning("Invalid cron_expr on connector=%s: %s", conn.id, expr)
                skipped += 1
                continue

            active_job = session.scalar(
                select(ConnectorSyncJob.id)
                .where(
                    ConnectorSyncJob.connector_id == conn.id,
                    ConnectorSyncJob.status.in_(["pending", "running"]),
                )
                .limit(1)
            )
            if active_job is not None:
                skipped += 1
                continue

            recent_scheduled = session.scalar(
                select(ConnectorSyncJob.created_at)
                .where(
                    ConnectorSyncJob.connector_id == conn.id,
                    ConnectorSyncJob.trigger_type == "scheduled",
                )
                .order_by(ConnectorSyncJob.created_at.desc())
                .limit(1)
            )
            if recent_scheduled is not None:
                rec_utc = (
                    recent_scheduled.astimezone(UTC)
                    if recent_scheduled.tzinfo is not None
                    else recent_scheduled.replace(tzinfo=UTC)
                )
                if rec_utc >= minute_start:
                    skipped += 1
                    continue

            job = ConnectorSyncJob(
                knowledge_base_id=conn.knowledge_base_id,
                connector_id=conn.id,
                trigger_type="scheduled",
                status="pending",
                cursor_before=dict(conn.cursor_state or {}),
            )
            session.add(job)
            session.commit()
            session.refresh(job)
            try:
                sync_connector_task.delay(conn.knowledge_base_id, conn.id, job.id)
                dispatched.append(conn.id)
            except Exception as exc:
                job.status = "failed"
                job.error_message = f"定时调度投递失败: {exc}"[:500]
                job.finished_at = datetime.now(UTC)
                session.commit()
                logger.warning(
                    "Failed dispatching scheduled sync for connector=%s: %s", conn.id, exc
                )

    return {"status": "ok", "dispatched": len(dispatched), "skipped": skipped}
