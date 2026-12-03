"""Load Wiki evidence from isolated chunks, scoped by their owning source.

The caller must enforce authorization and exclude unavailable/deleted sources;
this module does not call a model or access the legacy shared vector store.
"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.services.wiki_evidence import WikiEvidence
from backend.db.knowledge_models import KnowledgeChunk, KnowledgeSource


def load_source_evidence(
    session: Session, *, knowledge_base_id: str, source_id: str,
    max_chunks: int = 100,
) -> list[WikiEvidence]:
    """Load ordered chunks for a scoped source; reject truncation instead of hiding it."""
    if not 1 <= max_chunks <= 1000:
        raise ValueError("invalid evidence limit")
    source = session.scalar(select(KnowledgeSource.id).where(
        KnowledgeSource.id == source_id,
        KnowledgeSource.knowledge_base_id == knowledge_base_id,
    ))
    if source is None:
        raise LookupError("source not found in knowledge base")
    chunks = session.scalars(select(KnowledgeChunk).where(
        KnowledgeChunk.source_id == source_id,
    ).order_by(KnowledgeChunk.sequence).limit(max_chunks + 1)).all()
    if len(chunks) > max_chunks:
        raise ValueError("source exceeds evidence limit; explicit batching required")
    return [WikiEvidence(chunk.id, source_id, knowledge_base_id, chunk.content)
            for chunk in chunks if chunk.content.strip()]
