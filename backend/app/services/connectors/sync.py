"""外部数据源增量同步编排器：严格复用 Phase 2 统一入库与删除主干道。"""

from __future__ import annotations

import hashlib
import logging
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from backend.app.config import Settings
from backend.app.services.connectors.base import (
    ConnectorFetchResult,
    ConnectorItem,
    ConnectorProvider,
)
from backend.app.services.ingestion.pipeline import stage_kb_source
from backend.app.services.kb_pipeline import (
    PipelineStageError,
    delete_kb_source,
    mark_source_failed,
    run_kb_source_pipeline,
)
from backend.app.services.wiki import enqueue_kb_wiki_sync, is_wiki_auto_sync_enabled_for_kb
from backend.db.connector_models import ConnectorSyncJob, DataSourceConnector
from backend.db.knowledge_models import KnowledgeBase, KnowledgeSource
from backend.docparser.validator import validate_and_sniff

logger = logging.getLogger(__name__)

_CONNECTOR_LOCKS_GUARD = threading.Lock()
_ACTIVE_CONNECTOR_LOCKS: set[str] = set()
_MAX_ITEM_ERRORS = 50


class ConnectorBusyError(RuntimeError):
    """同一连接器正在执行同步任务。"""


@contextmanager
def connector_lock(session: Session, connector_id: str) -> Iterator[None]:
    """获取连接器级非阻塞互斥锁（MySQL GET_LOCK / 单测进程内锁）。"""
    bind = session.get_bind()
    dialect_name = bind.dialect.name if bind is not None else ""
    lock_key = f"kb_conn_{connector_id}"[:64]

    if dialect_name == "mysql":
        acquired = session.execute(
            text("SELECT GET_LOCK(:lock_key, 0)"),
            {"lock_key": lock_key},
        ).scalar()
        if acquired != 1:
            raise ConnectorBusyError(f"连接器 {connector_id} 正在同步中，请勿重复触发")
        try:
            yield
        finally:
            try:
                session.execute(
                    text("SELECT RELEASE_LOCK(:lock_key)"),
                    {"lock_key": lock_key},
                )
            except Exception:
                logger.warning("Failed releasing MySQL lock for connector=%s", connector_id)
        return

    with _CONNECTOR_LOCKS_GUARD:
        if connector_id in _ACTIVE_CONNECTOR_LOCKS:
            raise ConnectorBusyError(f"连接器 {connector_id} 正在同步中，请勿重复触发")
        _ACTIVE_CONNECTOR_LOCKS.add(connector_id)
    try:
        yield
    finally:
        with _CONNECTOR_LOCKS_GUARD:
            _ACTIVE_CONNECTOR_LOCKS.discard(connector_id)


def _format_error(exc: Exception) -> str:
    msg = str(exc).strip()
    raw = f"{type(exc).__name__}: {msg}" if msg else type(exc).__name__
    return raw[:500]


def _append_item_error(
    errors: list[dict[str, str]],
    *,
    external_id: str,
    filename: str,
    error: str,
) -> None:
    if len(errors) < _MAX_ITEM_ERRORS:
        errors.append(
            {
                "external_id": external_id[:255],
                "filename": filename[:255],
                "error": error[:500],
            }
        )


def _resolve_swap_collisions(
    session: Session,
    *,
    kb_id: str,
    items: list[ConnectorItem],
    existing_by_ext: dict[str, KnowledgeSource],
    settings: Settings,
    asset_root: Path,
) -> None:
    """预清理同批次互换内容（a.md <-> b.md）或改名碰撞的旧记录，避免 uq_kb_source_hash 冲突。"""
    incoming_hashes: dict[str, str] = {}
    for item in items:
        incoming_hashes[item.external_id] = hashlib.sha256(item.content).hexdigest()

    changed_exts = {
        ext_id
        for ext_id, new_hash in incoming_hashes.items()
        if ext_id in existing_by_ext and existing_by_ext[ext_id].source_sha256 != new_hash
    }
    if not changed_exts:
        return

    needed_hashes = {incoming_hashes[ext_id] for ext_id in changed_exts}
    for ext_id, src in list(existing_by_ext.items()):
        if ext_id in changed_exts and src.source_sha256 in needed_hashes:
            delete_kb_source(
                session,
                knowledge_base_id=kb_id,
                source_id=src.id,
                settings=settings,
                asset_root=asset_root,
            )
            session.commit()
            existing_by_ext.pop(ext_id, None)


def sync_connector(
    session: Session,
    *,
    connector: DataSourceConnector,
    provider: ConnectorProvider,
    settings: Settings,
    trigger_type: str = "manual",
    triggered_by: str | None = None,
    existing_job: ConnectorSyncJob | None = None,
) -> ConnectorSyncJob:
    """执行单次连接器增量同步：拉取 -> 失效删除 -> 碰撞协调 -> 统一管道入库 -> Wiki 联动。"""
    kb_id = connector.knowledge_base_id
    asset_root = Path(getattr(settings, "kb_asset_dir", Path("data/kb_assets")))
    max_bytes = int(getattr(settings, "kb_max_upload_bytes", 20 * 1024 * 1024))

    with connector_lock(session, connector.id):
        now_start = datetime.now(UTC)
        cursor_before = dict(connector.cursor_state or {})
        if existing_job is not None:
            job = existing_job
            job.status = "running"
            job.started_at = now_start
            job.cursor_before = cursor_before
            job.error_message = None
            job.item_errors = []
        else:
            job = ConnectorSyncJob(
                knowledge_base_id=kb_id,
                connector_id=connector.id,
                trigger_type=trigger_type,
                triggered_by=triggered_by,
                status="running",
                cursor_before=cursor_before,
                started_at=now_start,
            )
            session.add(job)
        connector.last_sync_status = "running"
        session.commit()

        try:
            fetch_res: ConnectorFetchResult = provider.fetch_items(cursor=cursor_before)
        except Exception as exc:
            err_msg = _format_error(exc)
            now_fail = datetime.now(UTC)
            job.status = "failed"
            job.error_message = err_msg
            job.finished_at = now_fail
            connector.last_sync_at = now_fail
            connector.last_sync_status = "failed"
            connector.last_error = err_msg
            session.commit()
            return job

        item_errors: list[dict[str, str]] = []
        failed_count = 0
        for f_err in fetch_res.fetch_errors:
            failed_count += 1
            _append_item_error(
                item_errors,
                external_id=str(f_err.get("external_id") or ""),
                filename=str(f_err.get("filename") or ""),
                error=str(f_err.get("error") or "fetch error"),
            )

        existing_sources = list(
            session.scalars(
                select(KnowledgeSource).where(
                    KnowledgeSource.knowledge_base_id == kb_id,
                    KnowledgeSource.connector_id == connector.id,
                )
            ).all()
        )
        existing_by_ext: dict[str, KnowledgeSource] = {
            src.external_id: src for src in existing_sources if src.external_id
        }

        seen_ext = {item.external_id for item in fetch_res.items} | set(
            fetch_res.skipped_unchanged_ids
        )

        # Step 1: 失效源清理先行（释放 source_sha256 槽位并撤回向量/图谱/标脏 Wiki）
        deleted_count = 0
        for ext_id, old_src in list(existing_by_ext.items()):
            if ext_id in seen_ext or old_src.status == "deleted":
                continue
            try:
                if delete_kb_source(
                    session,
                    knowledge_base_id=kb_id,
                    source_id=old_src.id,
                    settings=settings,
                    asset_root=asset_root,
                ):
                    deleted_count += 1
                session.commit()
                existing_by_ext.pop(ext_id, None)
            except Exception as exc:
                session.rollback()
                failed_count += 1
                _append_item_error(
                    item_errors,
                    external_id=ext_id,
                    filename=old_src.filename,
                    error=_format_error(exc),
                )

        # Step 2: 预清理同批互换内容导致的哈希碰撞
        _resolve_swap_collisions(
            session,
            kb_id=kb_id,
            items=fetch_res.items,
            existing_by_ext=existing_by_ext,
            settings=settings,
            asset_root=asset_root,
        )

        # Step 3: 逐条校验并经由 Phase 2 统一入库管道处理
        added_count = 0
        updated_count = 0
        skipped_count = len(fetch_res.skipped_unchanged_ids)

        for item in fetch_res.items:
            try:
                validated = validate_and_sniff(
                    item.content,
                    filename=item.filename,
                    max_file_bytes=max_bytes,
                )
            except Exception as exc:
                failed_count += 1
                _append_item_error(
                    item_errors,
                    external_id=item.external_id,
                    filename=item.filename,
                    error=_format_error(exc),
                )
                continue

            existing_ext_src = existing_by_ext.get(item.external_id)
            if (
                existing_ext_src is not None
                and existing_ext_src.source_sha256 == validated.sha256
                and existing_ext_src.filename == validated.filename
                and existing_ext_src.status == "ready"
            ):
                skipped_count += 1
                continue

            collision = session.scalar(
                select(KnowledgeSource).where(
                    KnowledgeSource.knowledge_base_id == kb_id,
                    KnowledgeSource.source_sha256 == validated.sha256,
                )
            )
            if collision is not None and (
                existing_ext_src is None or collision.id != existing_ext_src.id
            ):
                if existing_ext_src is not None:
                    delete_kb_source(
                        session,
                        knowledge_base_id=kb_id,
                        source_id=existing_ext_src.id,
                        settings=settings,
                        asset_root=asset_root,
                    )
                    session.commit()
                    existing_by_ext.pop(item.external_id, None)
                skipped_count += 1
                continue

            is_update = existing_ext_src is not None
            staged_src: KnowledgeSource | None = None
            try:
                staged_src, should_process = stage_kb_source(
                    session,
                    knowledge_base_id=kb_id,
                    filename=item.filename,
                    content=item.content,
                    settings=settings,
                    asset_root=asset_root,
                    force_reparse=is_update,
                    source_type=connector.connector_type,
                    connector_id=connector.id,
                    external_id=item.external_id,
                    existing_source=existing_ext_src,
                )
                session.commit()
                existing_by_ext[item.external_id] = staged_src

                if not should_process:
                    skipped_count += 1
                    continue

                run_kb_source_pipeline(
                    session,
                    knowledge_base_id=kb_id,
                    source_id=staged_src.id,
                    settings=settings,
                    force_reparse=is_update,
                )
                session.commit()
                if is_update:
                    updated_count += 1
                else:
                    added_count += 1
            except PipelineStageError as exc:
                session.rollback()
                if staged_src is not None:
                    mark_source_failed(
                        session,
                        source_id=staged_src.id,
                        stage=exc.stage,
                        exc=exc.cause,
                    )
                    session.commit()
                failed_count += 1
                _append_item_error(
                    item_errors,
                    external_id=item.external_id,
                    filename=item.filename,
                    error=_format_error(exc.cause),
                )
            except Exception as exc:
                session.rollback()
                if staged_src is not None:
                    mark_source_failed(
                        session,
                        source_id=staged_src.id,
                        stage="connector",
                        exc=exc,
                    )
                    session.commit()
                failed_count += 1
                _append_item_error(
                    item_errors,
                    external_id=item.external_id,
                    filename=item.filename,
                    error=_format_error(exc),
                )

        # Step 4: 汇总同步任务状态、游标与 Auto-Wiki 联动
        now_end = datetime.now(UTC)
        total_processed = added_count + updated_count + skipped_count + deleted_count
        if failed_count > 0 and total_processed > 0:
            final_status = "partial_failed"
        elif failed_count > 0:
            final_status = "failed"
        else:
            final_status = "success"

        job.status = final_status
        job.scanned_count = max(
            int(fetch_res.scanned_count or 0),
            len(fetch_res.items) + len(fetch_res.skipped_unchanged_ids),
        )
        job.added_count = added_count
        job.updated_count = updated_count
        job.skipped_count = skipped_count
        job.deleted_count = deleted_count
        job.failed_count = failed_count
        job.cursor_after = dict(fetch_res.new_cursor or {})
        job.item_errors = item_errors
        job.error_message = item_errors[0]["error"] if item_errors else None
        job.finished_at = now_end

        connector.cursor_state = dict(fetch_res.new_cursor or {})
        connector.last_sync_at = now_end
        connector.last_sync_status = final_status
        connector.last_error = job.error_message
        session.commit()

        if (added_count + updated_count + deleted_count) > 0:
            kb = session.get(KnowledgeBase, kb_id)
            if kb is not None and is_wiki_auto_sync_enabled_for_kb(kb, settings):
                enqueue_kb_wiki_sync(kb_id)

        return job
