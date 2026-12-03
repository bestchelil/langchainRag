"""Administrator-operated, isolated snapshot registration; no legacy index writes.

The caller supplies a validated snapshot and independently measured source hash.
A matching hash is necessary but not sufficient to establish provenance: the
artifact storage and the parsing service must also be trusted.
"""

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.services.knowledge_isolation import ValidatedSnapshot
from backend.db.knowledge_models import KnowledgeBase, KnowledgeSource


def register_source(
    session: Session, *, knowledge_base_id: str, filename: str,
    source_sha256: str, snapshot_id: str, snapshot: ValidatedSnapshot,
) -> KnowledgeSource:
    """Register validated metadata only; caller owns commit/rollback and authorization.

    This does not copy the snapshot, establish artifact authenticity, or create
    retrievable chunks. The caller must independently obtain the source hash;
    matching hashes alone cannot authenticate the snapshot or parsing service.
    The unique DB constraint handles duplicate races.
    """
    if session.get(KnowledgeBase, knowledge_base_id) is None:
        raise LookupError("knowledge base not found")
    if not filename or len(filename) > 255 or "/" in filename or "\\" in filename:
        raise ValueError("invalid display filename")
    if not re.fullmatch(r"[0-9a-f]{64}", source_sha256):
        raise ValueError("invalid source SHA-256")
    if not re.fullmatch(r"[0-9a-f]{32}", snapshot_id):
        raise ValueError("invalid snapshot identifier")
    if snapshot.snapshot_id != snapshot_id:
        raise ValueError("snapshot identifier does not match validated snapshot")
    if not snapshot.markdown.strip():
        raise ValueError("empty snapshot")
    if snapshot.source_sha256 is None or snapshot.source_sha256 != source_sha256:
        raise ValueError("snapshot source provenance missing or does not match")
    if session.scalar(select(KnowledgeSource.id).where(
        KnowledgeSource.knowledge_base_id == knowledge_base_id,
        KnowledgeSource.source_sha256 == source_sha256,
    )) is not None:
        raise ValueError("source already registered in this knowledge base")
    source = KnowledgeSource(
        knowledge_base_id=knowledge_base_id, filename=filename,
        source_sha256=source_sha256, artifact_path=snapshot_id,
    )
    session.add(source)
    session.flush()
    return source
