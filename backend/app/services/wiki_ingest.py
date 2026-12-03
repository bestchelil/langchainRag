"""Cross-document Wiki aggregation, human-protected updates, and auto-linkification."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.services.wiki_evidence_repository import load_source_evidence
from backend.app.services.wiki_generate import generate_drafts
from backend.app.services.wiki_linkify import LinkRef, linkify_content
from backend.app.services.wiki_store import edit_page
from backend.db.knowledge_models import KnowledgeSource
from backend.db.wiki_models import WikiPage


@dataclass(frozen=True)
class WikiIngestSummary:
    created_pages: int
    updated_pages: int
    linkified_pages: int


def _slugify(title: str) -> str:
    cleaned = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", title.strip().lower()).strip("-")
    return cleaned[:200] or "topic"


async def ingest_kb_wiki(
    session: Session,
    *,
    knowledge_base_id: str,
    invoke_fn: Callable[[str], Awaitable[str]],
    auto_linkify: bool = True,
) -> WikiIngestSummary:
    """Aggregate all ready sources in a KB into WikiPages, protecting human edits & linkifying."""
    sources = list(
        session.scalars(
            select(KnowledgeSource).where(
                KnowledgeSource.knowledge_base_id == knowledge_base_id,
                KnowledgeSource.status == "ready",
            )
        ).all()
    )
    if not sources:
        return WikiIngestSummary(created_pages=0, updated_pages=0, linkified_pages=0)

    all_evidence = []
    for src in sources:
        all_evidence.extend(
            load_source_evidence(
                session,
                knowledge_base_id=knowledge_base_id,
                source_id=src.id,
            )
        )

    drafts = await generate_drafts(
        all_evidence,
        knowledge_base_id=knowledge_base_id,
        generate=invoke_fn,
    )

    created = 0
    updated = 0
    for draft in drafts:
        slug = _slugify(draft.topic.title)
        existing = session.scalar(
            select(WikiPage).where(
                WikiPage.knowledge_base_id == knowledge_base_id,
                WikiPage.slug == slug,
            )
        )
        refs = [
            {"chunk_id": ev.chunk_id, "document_id": ev.document_id}
            for ev in draft.topic.evidence
        ]
        if existing is None:
            session.add(
                WikiPage(
                    knowledge_base_id=knowledge_base_id,
                    slug=slug,
                    title=draft.topic.title,
                    page_type=draft.topic.page_type,
                    content=draft.content,
                    version=1,
                    evidence_refs=refs,
                    status="draft",
                    human_edited=False,
                )
            )
            created += 1
        else:
            if existing.content != draft.content or existing.title != draft.topic.title:
                edit_page(
                    session,
                    page_id=existing.id,
                    knowledge_base_id=knowledge_base_id,
                    expected_version=existing.version,
                    title=draft.topic.title,
                    content=draft.content,
                    is_human=False,
                )
                updated += 1

    session.flush()

    linkified = 0
    if auto_linkify:
        pages = list(
            session.scalars(
                select(WikiPage).where(WikiPage.knowledge_base_id == knowledge_base_id)
            ).all()
        )
        refs = [LinkRef(slug=p.slug, match_text=p.title) for p in pages]
        for page in pages:
            new_content, changed = linkify_content(
                page.content, refs, self_slug=page.slug
            )
            if changed:
                edit_page(
                    session,
                    page_id=page.id,
                    knowledge_base_id=knowledge_base_id,
                    expected_version=page.version,
                    title=page.title,
                    content=new_content,
                    is_human=False,
                )
                linkified += 1

    session.flush()
    return WikiIngestSummary(
        created_pages=created,
        updated_pages=updated,
        linkified_pages=linkified,
    )
