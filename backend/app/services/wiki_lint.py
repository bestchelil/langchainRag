"""Wiki structural & evidence lint checks inspired by WeKnora wiki_lint.go."""

from __future__ import annotations

import re
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.db.knowledge_models import KnowledgeChunk, KnowledgeSource
from backend.db.wiki_models import WikiPage

_WIKI_LINK_RE = re.compile(r"\[\[([^\]|]+)(?:\|[^\]]+)?\]\]")


@dataclass(frozen=True)
class WikiLintIssue:
    page_id: str
    slug: str
    issue_type: str  # broken_link | orphan_page | invalid_evidence
    detail: str


def lint_kb_wiki(session: Session, knowledge_base_id: str) -> list[WikiLintIssue]:
    """Check all WikiPages in a KB for broken [[slug]] links, orphans, and stale evidence."""
    pages = list(
        session.scalars(
            select(WikiPage).where(WikiPage.knowledge_base_id == knowledge_base_id)
        ).all()
    )
    if not pages:
        return []

    known_slugs = {p.slug for p in pages}
    incoming_counts: dict[str, int] = {p.slug: 0 for p in pages}
    valid_chunk_ids = set(
        session.scalars(
            select(KnowledgeChunk.id)
            .join(KnowledgeSource, KnowledgeChunk.source_id == KnowledgeSource.id)
            .where(KnowledgeSource.knowledge_base_id == knowledge_base_id)
        ).all()
    )

    issues: list[WikiLintIssue] = []

    for page in pages:
        # 1. Check [[slug]] links
        for match in _WIKI_LINK_RE.finditer(page.content):
            target = match.group(1).strip()
            if target not in known_slugs:
                issues.append(
                    WikiLintIssue(
                        page_id=page.id,
                        slug=page.slug,
                        issue_type="broken_link",
                        detail=f"Broken link [[{target}]]",
                    )
                )
            elif target != page.slug:
                incoming_counts[target] = incoming_counts.get(target, 0) + 1

        # 2. Check evidence_refs
        refs = page.evidence_refs or []
        if not refs:
            issues.append(
                WikiLintIssue(
                    page_id=page.id,
                    slug=page.slug,
                    issue_type="invalid_evidence",
                    detail="Page has no evidence references",
                )
            )
        else:
            for ref in refs:
                cid = ref.get("chunk_id") if isinstance(ref, dict) else None
                if not cid or cid not in valid_chunk_ids:
                    issues.append(
                        WikiLintIssue(
                            page_id=page.id,
                            slug=page.slug,
                            issue_type="invalid_evidence",
                            detail=f"Missing or foreign chunk_id: {cid}",
                        )
                    )

    # 3. Orphan check (ignore index/overview pages)
    if len(pages) > 1:
        for page in pages:
            if page.page_type != "index" and incoming_counts.get(page.slug, 0) == 0:
                issues.append(
                    WikiLintIssue(
                        page_id=page.id,
                        slug=page.slug,
                        issue_type="orphan_page",
                        detail=f"No other wiki page links to [[{page.slug}]]",
                    )
                )

    return issues
