"""Build bounded, isolated QA context from already-authorized vector hits.

This module deliberately does not call a model or legacy retrieval.  An API adapter
may use it only after ``search_knowledge_base`` has completed its SQL re-checks.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from backend.app.services.knowledge_vector import KnowledgeSearchHit


class KnowledgeQAError(ValueError):
    """The supplied isolated hits cannot safely form a QA context."""


@dataclass(frozen=True)
class KnowledgeContextItem:
    source_id: str
    chunk_id: str
    filename: str
    sequence: int
    score: float
    content: str


def build_knowledge_context(
    hits: Sequence[KnowledgeSearchHit],
    *,
    knowledge_base_id: str,
    max_chars: int = 12_000,
) -> list[KnowledgeContextItem]:
    """Convert verified hits to a bounded context without cross-KB fallback.

    Empty results are valid and return an empty list; callers must not invoke a
    model when the result is empty.  The character budget is applied in hit order.
    """
    if not isinstance(knowledge_base_id, str) or not knowledge_base_id.strip():
        raise ValueError("knowledge_base_id is required")
    if isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars < 1:
        raise ValueError("max_chars must be a positive integer")
    # Validate the entire result set before applying the budget: an invalid hit
    # beyond the truncation boundary must not be silently accepted.
    for hit in hits:
        if hit.source.knowledge_base_id != knowledge_base_id:
            raise KnowledgeQAError("context hit belongs to another knowledge base")
        if hit.chunk.source_id != hit.source.id:
            raise KnowledgeQAError("context hit source mismatch")
    result: list[KnowledgeContextItem] = []
    used = 0
    for hit in hits:
        content = hit.chunk.content.strip()
        if not content:
            continue
        remaining = max_chars - used
        if remaining <= 0:
            break
        excerpt = content[:remaining]
        result.append(
            KnowledgeContextItem(
                source_id=hit.source.id,
                chunk_id=hit.chunk.id,
                filename=hit.source.filename,
                sequence=hit.chunk.sequence,
                score=hit.score,
                content=excerpt,
            )
        )
        used += len(excerpt)
    return result
