"""Persist generated Wiki drafts for review, without calling a model or committing.

Authorization is the caller's responsibility. WikiPage has no publication state;
all pages stored through this service must be treated as review-only. The caller
must keep the transaction open and decide whether to commit or roll it back.
"""

import hashlib

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.services.wiki_generate import WikiDraft
from backend.db.knowledge_models import KnowledgeChunk, KnowledgeSource
from backend.db.wiki_models import WikiPage


class WikiDraftDuplicateError(ValueError):
    """A page for the normalized title already exists in this knowledge base."""


def persist_draft(session: Session, *, knowledge_base_id: str, draft: WikiDraft) -> WikiPage:
    """Revalidate the exact cited source snapshots and insert one new review page.

    Slugs are hashes of normalized, case-folded titles (not paths or model output).
    Existing pages are never updated. A concurrent duplicate may instead raise a
    database IntegrityError on flush; the caller must roll back that transaction.
    """
    topic = draft.topic
    title = " ".join(topic.title.split())
    if not knowledge_base_id or not title or len(title) > 512:
        raise ValueError("invalid knowledge base or Wiki title")
    if topic.page_type not in {"entity", "concept"}:
        raise ValueError("unsupported Wiki page type")
    if not isinstance(draft.content, str) or not draft.content.strip():
        raise ValueError("empty Wiki draft")
    if not topic.evidence:
        raise ValueError("Wiki draft requires evidence")
    slug = "draft-" + hashlib.sha256(title.casefold().encode("utf-8")).hexdigest()
    refs = []
    seen = set()
    # Reflect pending source/chunk changes before validating database snapshots.
    session.flush()
    # Scalar columns bypass ORM identity-map snapshots; no autoflush before checks.
    with session.no_autoflush:
        for evidence in topic.evidence:
            if (not evidence.chunk_id or not evidence.document_id
                    or evidence.knowledge_base_id != knowledge_base_id
                    or not isinstance(evidence.content, str) or not evidence.content.strip()):
                raise ValueError("invalid or foreign Wiki evidence")
            row = session.execute(select(KnowledgeChunk.content).join(
                KnowledgeSource, KnowledgeChunk.source_id == KnowledgeSource.id,
            ).where(
                KnowledgeChunk.id == evidence.chunk_id,
                KnowledgeSource.id == evidence.document_id,
                KnowledgeSource.knowledge_base_id == knowledge_base_id,
            )).one_or_none()
            if row is None or row[0] != evidence.content or not row[0].strip():
                raise ValueError("missing, foreign or stale Wiki evidence")
            if evidence.chunk_id not in seen:
                refs.append({"chunk_id": evidence.chunk_id, "document_id": evidence.document_id})
                seen.add(evidence.chunk_id)
        if session.scalar(select(WikiPage.id).where(
            WikiPage.knowledge_base_id == knowledge_base_id, WikiPage.slug == slug,
        )) is not None or any(
            isinstance(item, WikiPage) and item.knowledge_base_id == knowledge_base_id
            and item.slug == slug for item in session.new
        ):
            raise WikiDraftDuplicateError("Wiki draft already exists")
    page = WikiPage(knowledge_base_id=knowledge_base_id, slug=slug, title=title,
                    page_type=topic.page_type, content=draft.content, version=1,
                    evidence_refs=refs)
    session.add(page)
    session.flush()
    return page
