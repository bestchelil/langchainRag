"""Fail-closed physical removal of already-soft-deleted documents."""

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from backend.app.config import get_settings
from backend.app.services import vector_store
from backend.db.models import AuditLog, DocumentChunk, PolicyDocument, User

logger = logging.getLogger(__name__)
DEFAULT_RETAIN_DAYS = 7


class PurgeError(RuntimeError):
    """A purge stopped; preceding documents may already have committed."""

    def __init__(self, document_id: str, deleted_count: int, stage: str):
        self.document_id = document_id
        self.deleted_count = deleted_count
        self.stage = stage
        super().__init__(f"清扫失败 document_id={document_id} stage={stage} 已清除={deleted_count}")


def deleted_documents_query(*, retain_days: int | None = DEFAULT_RETAIN_DAYS):
    """None selects every tombstone; a nonnegative day count applies retention."""
    if retain_days is not None and retain_days < 0:
        raise ValueError("retain_days 必须为非负数或 None")
    query = select(PolicyDocument.id).where(PolicyDocument.deleted_at.is_not(None))
    if retain_days is not None:
        cutoff = datetime.now(UTC) - timedelta(days=retain_days)
        query = query.where(PolicyDocument.deleted_at < cutoff)
    return query.order_by(PolicyDocument.deleted_at, PolicyDocument.id)


def purge_deleted_documents(
    session: Session,
    *,
    retain_days: int | None = DEFAULT_RETAIN_DAYS,
    actor: User | None = None,
    ip: str | None = None,
) -> int:
    """Purge eligible tombstones, committing each document independently.

    Milvus must acknowledge deletion before file/DB removal. A failure keeps the
    tombstone for later reconciliation/retry; already-committed rows remain done.
    Passing retain_days=None explicitly purges *all* soft-deleted documents.
    """
    document_ids = list(session.scalars(deleted_documents_query(retain_days=retain_days)).all())
    removed = 0
    for document_id in document_ids:
        try:
            # Lock and recheck eligibility, so a concurrent restoration cannot be purged.
            doc = session.scalar(
                select(PolicyDocument)
                .where(PolicyDocument.id == document_id, PolicyDocument.deleted_at.is_not(None))
                .with_for_update()
            )
            if doc is None:
                session.rollback()
                continue
            deleted_at = doc.deleted_at
            if deleted_at.tzinfo is None:
                deleted_at = deleted_at.replace(tzinfo=UTC)
            if retain_days is not None and deleted_at >= (
                datetime.now(UTC) - timedelta(days=retain_days)
            ):
                session.rollback()
                continue
            settings = get_settings()
            try:
                client = vector_store.get_milvus_client(settings.milvus_uri)
                # An absent collection has no vectors; connection/query errors must
                # propagate so the tombstone is retained for later reconciliation.
                if client.has_collection(settings.milvus_collection):
                    vector_store.delete_document_vectors(
                        client, settings.milvus_collection, document_id
                    )
            except Exception as exc:
                raise PurgeError(document_id, removed, "milvus") from exc
            try:
                # Missing files are fine (soft_delete normally removed them already).
                Path(doc.stored_path).unlink(missing_ok=True)
            except OSError as exc:
                raise PurgeError(document_id, removed, "file") from exc
            session.execute(delete(DocumentChunk).where(DocumentChunk.document_id == document_id))
            session.delete(doc)
            session.add(
                AuditLog(
                    user_id=actor.id if actor else None,
                    username=actor.username if actor else "system",
                    action="purge_deleted",
                    resource_type="policy_document",
                    resource_id=document_id,
                    detail=doc.filename,
                    ip=ip,
                )
            )
            session.commit()
            removed += 1
            logger.info(
                "已物理清除软删文档 document_id=%s actor=%s",
                document_id,
                actor.username if actor else "system",
            )
        except Exception:
            session.rollback()
            logger.exception("物理清扫中断 document_id=%s 已清除=%s", document_id, removed)
            raise
    return removed
