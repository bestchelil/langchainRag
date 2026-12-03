"""Explicitly scoped, original-offset chunking for isolated sources.

This prototype does not write to legacy chunk tables or vector collections. It
uses simple bounded slices; table semantics and embedding retrieval remain work
for later and must not be represented as verified here.
"""

import hashlib

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.services.knowledge_isolation import ValidatedSnapshot
from backend.app.services.weknora_reader import ParsedDocument
from backend.db.knowledge_models import KnowledgeChunk, KnowledgeSource


def create_source_chunks(
    session: Session, *, knowledge_base_id: str, source_id: str,
    parsed: ParsedDocument, snapshot: ValidatedSnapshot, chunk_size: int = 1000,
) -> list[KnowledgeChunk]:
    """Create chunks in the caller transaction; requires externally validated artifact.

    Source identity and scope are checked before inserting. The caller is
    responsible for administrator authorization, validated immutable bytes,
    committing or rolling back, and ensuring an artifact is not replaced later.
    """
    if not 1 <= chunk_size <= 10000:
        raise ValueError("invalid chunk size")
    source = session.scalar(select(KnowledgeSource).where(
        KnowledgeSource.id == source_id, KnowledgeSource.knowledge_base_id == knowledge_base_id,
    ))
    if source is None:
        raise LookupError("source not found in knowledge base")
    if (source.artifact_path != snapshot.snapshot_id or parsed.source_sha256 is None
            or source.source_sha256 != parsed.source_sha256
            or snapshot.source_sha256 != parsed.source_sha256
            or snapshot.markdown != parsed.markdown
            or hashlib.sha256(parsed.markdown.encode("utf-8")).hexdigest()
            != snapshot.markdown_sha256):
        raise ValueError("source does not match validated artifact")
    if not parsed.markdown.strip():
        raise ValueError("empty parsed markdown")
    existing = select(KnowledgeChunk.id).where(KnowledgeChunk.source_id == source_id).limit(1)
    if session.scalar(existing):
        raise ValueError("source already has chunks")
    chunks = []
    for start in range(0, len(parsed.markdown), chunk_size):
        end = min(start + chunk_size, len(parsed.markdown))
        item = KnowledgeChunk(
            source_id=source.id, sequence=len(chunks), start_offset=start, end_offset=end,
            # Locator metadata is not integrity-bound by the current manifest.
            # Do not persist caller-provided coordinates until that is fixed.
            content=snapshot.markdown[start:end], locators=[],
        )
        session.add(item)
        chunks.append(item)
    session.flush()
    return chunks


def list_source_chunks(
    session: Session, *, knowledge_base_id: str, source_id: str,
) -> list[KnowledgeChunk]:
    """Return only chunks from a source belonging to the supplied knowledge base."""
    source = session.scalar(select(KnowledgeSource.id).where(
        KnowledgeSource.id == source_id, KnowledgeSource.knowledge_base_id == knowledge_base_id,
    ))
    if source is None:
        raise LookupError("source not found in knowledge base")
    return list(session.scalars(select(KnowledgeChunk).where(
        KnowledgeChunk.source_id == source_id,
    ).order_by(KnowledgeChunk.sequence)).all())
