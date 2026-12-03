"""Wiki structural & evidence lint checks inspired by WeKnora wiki_lint.go."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.db.knowledge_models import KnowledgeChunk, KnowledgeSource
from backend.db.wiki_models import WikiPage

_WIKI_LINK_RE = re.compile(r"\[\[([^\]|]+)(?:\|[^\]]+)?\]\]")


@dataclass(frozen=True)
class WikiLintIssue:
    page_id: str
    slug: str
    issue_type: str  # broken_link | orphan_page | invalid_evidence | empty_content | stale_ref
    detail: str


def lint_kb_wiki(session: Session, knowledge_base_id: str) -> list[WikiLintIssue]:
    """Check WikiPages for broken [[slug]] links, orphans, empty content, and stale refs."""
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
            .where(
                KnowledgeSource.knowledge_base_id == knowledge_base_id,
                KnowledgeSource.status != "deleted",
            )
        ).all()
    )
    valid_source_ids = set(
        session.scalars(
            select(KnowledgeSource.id).where(
                KnowledgeSource.knowledge_base_id == knowledge_base_id,
                KnowledgeSource.status != "deleted",
            )
        ).all()
    )

    issues: list[WikiLintIssue] = []

    for page in pages:
        if not (page.content or "").strip() or len((page.content or "").strip()) < 10:
            if page.page_type != "index":
                issues.append(
                    WikiLintIssue(
                        page_id=page.id,
                        slug=page.slug,
                        issue_type="empty_content",
                        detail="Page content is empty or too short",
                    )
                )

        # 1. Check [[slug]] links
        for match in _WIKI_LINK_RE.finditer(page.content or ""):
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

        # 2. Check evidence_refs (optional on index pages)
        refs = page.evidence_refs or []
        if not refs and page.page_type != "index":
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

        # 3. Check source_refs freshness
        for sid in page.source_refs or []:
            if isinstance(sid, str) and sid and sid not in valid_source_ids:
                issues.append(
                    WikiLintIssue(
                        page_id=page.id,
                        slug=page.slug,
                        issue_type="stale_ref",
                        detail=f"Stale source_id reference: {sid}",
                    )
                )

    # 4. Orphan check (ignore index and summary pages)
    content_pages = [p for p in pages if p.page_type not in {"index", "summary"}]
    if len(content_pages) > 1:
        for page in content_pages:
            if incoming_counts.get(page.slug, 0) == 0:
                issues.append(
                    WikiLintIssue(
                        page_id=page.id,
                        slug=page.slug,
                        issue_type="orphan_page",
                        detail=f"No other wiki page links to [[{page.slug}]]",
                    )
                )

    return issues


def compute_wiki_health(session: Session, knowledge_base_id: str) -> dict[str, Any]:
    """Summarize lint issues into an aggregate Wiki health score (0-100)."""
    pages = list(
        session.scalars(
            select(WikiPage).where(WikiPage.knowledge_base_id == knowledge_base_id)
        ).all()
    )
    issues = lint_kb_wiki(session, knowledge_base_id)
    counts = Counter(issue.issue_type for issue in issues)
    if not pages:
        score = 100
    else:
        penalty = (
            counts["broken_link"] * 8
            + counts["invalid_evidence"] * 10
            + counts["stale_ref"] * 8
            + counts["empty_content"] * 6
            + counts["orphan_page"] * 3
        )
        score = max(0, 100 - min(100, int(round(penalty / max(1, len(pages)) * 2))))
    return {
        "knowledge_base_id": knowledge_base_id,
        "total_pages": len(pages),
        "health_score": score,
        "issue_counts": dict(counts),
        "issues": [
            {
                "page_id": i.page_id,
                "slug": i.slug,
                "issue_type": i.issue_type,
                "detail": i.detail,
            }
            for i in issues
        ],
    }
