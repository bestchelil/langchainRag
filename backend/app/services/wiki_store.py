"""Transactional Wiki edits, publish state machine, diff, and rollback."""

import difflib

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from backend.db.wiki_models import WikiPage, WikiRevision


class WikiConflictError(ValueError):
    """The page changed since the editor loaded it."""


def edit_page(
    session: Session,
    *,
    page_id: str,
    knowledge_base_id: str,
    expected_version: int,
    title: str,
    content: str,
    is_human: bool = True,
) -> WikiPage:
    """Save changed title/body and historical snapshot in one caller transaction."""
    if not title.strip() or len(title) > 512 or not content.strip():
        raise ValueError("Wiki title and content must not be empty")
    page = session.scalar(
        select(WikiPage)
        .where(WikiPage.id == page_id, WikiPage.knowledge_base_id == knowledge_base_id)
        .execution_options(populate_existing=True)
    )
    if page is None:
        raise LookupError("Wiki page not found")
    if page.version != expected_version:
        raise WikiConflictError("Wiki page version conflict")
    if page.title == title and page.content == content:
        return page

    # Protect human-edited pages from silent auto-overwrites by marking pending_review.
    next_status = page.status
    next_human_edited = page.human_edited or is_human
    if not is_human and page.human_edited:
        next_status = "pending_review"

    result = session.execute(
        update(WikiPage)
        .where(
            WikiPage.id == page_id,
            WikiPage.knowledge_base_id == knowledge_base_id,
            WikiPage.version == expected_version,
        )
        .values(
            title=title,
            content=content,
            version=expected_version + 1,
            status=next_status,
            human_edited=next_human_edited,
        )
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        raise WikiConflictError("Wiki page version conflict")
    session.add(
        WikiRevision(
            page_id=page.id,
            version=expected_version,
            title=page.title,
            page_type=page.page_type,
            content=page.content,
            evidence_refs=list(page.evidence_refs),
        )
    )
    session.flush()
    session.refresh(page)
    return page


def publish_page(
    session: Session,
    *,
    page_id: str,
    knowledge_base_id: str,
    expected_version: int,
) -> WikiPage:
    """Promote current page version to published status."""
    page = session.scalar(
        select(WikiPage)
        .where(WikiPage.id == page_id, WikiPage.knowledge_base_id == knowledge_base_id)
        .execution_options(populate_existing=True)
    )
    if page is None:
        raise LookupError("Wiki page not found")
    if page.version != expected_version:
        raise WikiConflictError("Wiki page version conflict")
    page.status = "published"
    page.published_version = page.version
    session.flush()
    session.refresh(page)
    return page


def rollback_page(
    session: Session,
    *,
    page_id: str,
    knowledge_base_id: str,
    target_version: int,
    expected_version: int,
) -> WikiPage:
    """Restore content/title from a historical WikiRevision as a new version."""
    rev = session.scalar(
        select(WikiRevision).where(
            WikiRevision.page_id == page_id,
            WikiRevision.version == target_version,
        )
    )
    if rev is None:
        raise LookupError("Target revision not found")
    return edit_page(
        session,
        page_id=page_id,
        knowledge_base_id=knowledge_base_id,
        expected_version=expected_version,
        title=rev.title,
        content=rev.content,
        is_human=True,
    )


def diff_revisions(
    session: Session,
    *,
    page_id: str,
    knowledge_base_id: str,
    from_version: int,
    to_version: int,
) -> dict[str, object]:
    """Compute unified diff between two versions (including current live version)."""
    page = session.scalar(
        select(WikiPage).where(
            WikiPage.id == page_id, WikiPage.knowledge_base_id == knowledge_base_id
        )
    )
    if page is None:
        raise LookupError("Wiki page not found")

    def _load_content(ver: int) -> str:
        if ver == page.version:
            return page.content
        rev = session.scalar(
            select(WikiRevision).where(
                WikiRevision.page_id == page_id, WikiRevision.version == ver
            )
        )
        if rev is None:
            raise LookupError(f"Revision v{ver} not found")
        return rev.content

    left = _load_content(from_version).splitlines(keepends=True)
    right = _load_content(to_version).splitlines(keepends=True)
    diff_text = "".join(
        difflib.unified_diff(
            left,
            right,
            fromfile=f"v{from_version}",
            tofile=f"v{to_version}",
        )
    )
    return {"from_version": from_version, "to_version": to_version, "diff": diff_text}
