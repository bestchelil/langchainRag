"""外部数据源 Connectors Celery 异步同步任务。"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from celery import shared_task

from backend.app.config import get_settings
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
