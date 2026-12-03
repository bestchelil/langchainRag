"""Resumable ingestion: stable chunk IDs, durable batches and fail-closed publication."""

import logging
from typing import Any

from celery import shared_task
from sqlalchemy.orm import Session

from backend.app.services.processor import (
    DocumentBusyError,
    ProcessError,
    document_lock,
    process_document_by_id,
)
from backend.app.services.vector_store import VectorIndexError, index_document_by_id
from backend.db.models import DocumentStatus, TechnicalDocument
from backend.db.session import get_session_factory

logger = logging.getLogger(__name__)
MAX_RETRIES = 8
RETRY_BASE_DELAY = 15
RETRY_BACKOFF_MAX = 600


@shared_task(bind=True, max_retries=MAX_RETRIES)
def ingest_document_task(self: Any, document_id: str) -> str:
    """A connection mutex spans preparation, checkpoint commits and publication.

    Duplicate deliveries wait by retrying; they never mark the active owner's row
    failed. Worker loss releases the MySQL connection lock; late acknowledgement
    allows redelivery and resumes the last committed batch.
    """
    with get_session_factory()() as session:
        try:
            with document_lock(session, document_id):
                return _ingest_locked(self, session, document_id)
        except DocumentBusyError as exc:
            raise self.retry(exc=exc, countdown=RETRY_BASE_DELAY) from exc


def _ingest_locked(task: Any, session: Session, document_id: str) -> str:
    try:
        process_document_by_id(session, document_id)
        index_document_by_id(session, document_id)
    except ProcessError:
        raise  # Missing/unsupported source is permanent, including image-only PDF.
    except VectorIndexError as exc:
        if task.request.retries >= task.max_retries:
            _mark_failed(session, document_id, exc)
            raise
        _reset_to_pending(session, document_id)
        countdown = min(RETRY_BASE_DELAY * (2**task.request.retries), RETRY_BACKOFF_MAX)
        logger.warning("Index dependency failure; retry document_id=%s", document_id)
        raise task.retry(exc=exc, countdown=countdown) from exc
    except Exception as exc:
        _mark_failed(session, document_id, exc)
        raise
    return document_id


def _reset_to_pending(session: Session, document_id: str) -> None:
    doc = session.get(TechnicalDocument, document_id)
    if doc is not None:
        doc.status = DocumentStatus.pending
        doc.error_message = None
        session.commit()


def _mark_failed(session: Session, document_id: str, exc: Exception) -> None:
    logger.warning("Ingestion failed; error_type=%s", type(exc).__name__)
    session.rollback()
    doc = session.get(TechnicalDocument, document_id)
    if doc is not None:
        doc.status = DocumentStatus.failed
        doc.error_message = "文档入库失败，请稍后重试或联系管理员"
        session.commit()
