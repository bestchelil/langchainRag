"""Build review-only Wiki drafts from isolated knowledge source evidence.

This module never writes pages or invokes a model by itself. The caller must
check authorization before calling and supply an explicit model adapter.
"""

from sqlalchemy.orm import Session

from backend.app.services.wiki_evidence_repository import load_source_evidence
from backend.app.services.wiki_generate import GenerateText, WikiDraft, generate_drafts


async def generate_source_drafts(
    session: Session, *, knowledge_base_id: str, source_id: str, generate: GenerateText,
    max_chunks: int = 100, max_input_chars: int = 24000, max_topics: int = 20,
) -> list[WikiDraft]:
    """Read only scoped evidence, then use existing candidate/citation validation.

    Caller owns permission checks and model cost consent. No page is persisted or
    published; generated text must be reviewed and its evidence revalidated before
    storage. Long inputs are rejected, not silently truncated.
    """
    evidence = load_source_evidence(
        session, knowledge_base_id=knowledge_base_id, source_id=source_id,
        max_chunks=max_chunks,
    )
    return await generate_drafts(
        evidence, knowledge_base_id=knowledge_base_id, generate=generate,
        max_input_chars=max_input_chars, max_topics=max_topics,
    )
