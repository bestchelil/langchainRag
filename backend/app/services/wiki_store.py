"""Transactional Wiki edits, folders, link bookkeeping, publish, diff, and rollback."""

from __future__ import annotations

import difflib
import re
from typing import Any, cast

from sqlalchemy import select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from backend.db.wiki_models import WikiFolder, WikiPage, WikiRevision

WIKI_CATEGORY_MAX_DEPTH = 3

_FENCED_CODE_RE = re.compile(r"```[\s\S]*?```")
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_WIKI_LINK_RE = re.compile(r"\[\[([^\]|]+)(?:\|[^\]]+)?\]\]")
_TABLE_ROW_RE = re.compile(r"^\s*\|[^|\n]+\|", re.MULTILINE)


class WikiConflictError(ValueError):
    """The page changed since the editor loaded it."""


class WikiShrinkGuardError(ValueError):
    """Machine edit dropped too many Markdown table rows compared with the current page."""


def extract_out_links(content: str, *, self_slug: str = "") -> list[str]:
    """Extract sorted unique [[slug]] targets outside fenced/inline code blocks."""
    cleaned = _FENCED_CODE_RE.sub("", content or "")
    cleaned = _INLINE_CODE_RE.sub("", cleaned)
    links: list[str] = []
    seen: set[str] = set()
    for match in _WIKI_LINK_RE.finditer(cleaned):
        slug = match.group(1).strip()
        if not slug or slug == self_slug or slug in seen:
            continue
        seen.add(slug)
        links.append(slug)
    return links


def _count_table_rows(content: str) -> int:
    rows = 0
    for line in _TABLE_ROW_RE.findall(content or ""):
        stripped = line.strip()
        if re.fullmatch(r"[|\s:\-]+", stripped):
            continue
        rows += 1
    return rows


def folder_slugify(label: str) -> str:
    cleaned = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", label.strip().lower()).strip("-")
    return cleaned[:100] or "folder"


def ensure_folder_chain(
    session: Session,
    *,
    knowledge_base_id: str,
    path_labels: list[str],
) -> WikiFolder | None:
    """Create/reuse up to WIKI_CATEGORY_MAX_DEPTH folders along path_labels."""
    labels = [lbl.strip()[:120] for lbl in path_labels if lbl and lbl.strip()][
        :WIKI_CATEGORY_MAX_DEPTH
    ]
    if not labels:
        return None
    parent: WikiFolder | None = None
    slug_parts: list[str] = []
    for depth_idx, label in enumerate(labels, start=1):
        slug_parts.append(folder_slugify(label))
        full_slug = "/".join(slug_parts)
        existing = session.scalar(
            select(WikiFolder).where(
                WikiFolder.knowledge_base_id == knowledge_base_id,
                WikiFolder.slug == full_slug,
            )
        )
        if existing is not None:
            parent = existing
            continue
        folder = WikiFolder(
            knowledge_base_id=knowledge_base_id,
            parent_id=parent.id if parent is not None else None,
            name=label,
            slug=full_slug,
            depth=depth_idx,
        )
        session.add(folder)
        session.flush()
        parent = folder
    return parent


def compute_folder_category_path(
    session: Session,
    *,
    knowledge_base_id: str,
    folder_id: str | None,
) -> list[str]:
    if not folder_id:
        return []
    folders = {
        f.id: f
        for f in session.scalars(
            select(WikiFolder).where(WikiFolder.knowledge_base_id == knowledge_base_id)
        ).all()
    }
    labels: list[str] = []
    cur = folders.get(folder_id)
    seen: set[str] = set()
    while cur is not None and cur.id not in seen and len(labels) < WIKI_CATEGORY_MAX_DEPTH:
        seen.add(cur.id)
        labels.append(cur.name)
        cur = folders.get(cur.parent_id) if cur.parent_id else None
    labels.reverse()
    return labels


def move_page_to_folder(
    session: Session,
    *,
    knowledge_base_id: str,
    slug: str,
    folder_id: str | None,
) -> WikiPage:
    page = session.scalar(
        select(WikiPage).where(
            WikiPage.knowledge_base_id == knowledge_base_id,
            WikiPage.slug == slug,
        )
    )
    if page is None:
        raise LookupError("Wiki page not found")
    if folder_id:
        folder = session.scalar(
            select(WikiFolder).where(
                WikiFolder.id == folder_id,
                WikiFolder.knowledge_base_id == knowledge_base_id,
            )
        )
        if folder is None:
            raise LookupError("Wiki folder not found")
        cat_path = compute_folder_category_path(
            session, knowledge_base_id=knowledge_base_id, folder_id=folder_id
        )
        page.folder_id = folder_id
        page.category_path = cat_path
        page.wiki_path = "/".join([*cat_path, page.title])
    else:
        page.folder_id = None
        page.category_path = []
        page.wiki_path = page.title
    session.flush()
    return page


def prune_empty_folders(session: Session, knowledge_base_id: str) -> int:
    """Delete leaf folders that contain no pages or child folders."""
    removed = 0
    while True:
        folders = list(
            session.scalars(
                select(WikiFolder).where(WikiFolder.knowledge_base_id == knowledge_base_id)
            ).all()
        )
        if not folders:
            break
        used_folder_ids = {
            fid
            for fid in session.scalars(
                select(WikiPage.folder_id).where(
                    WikiPage.knowledge_base_id == knowledge_base_id,
                    WikiPage.folder_id.is_not(None),
                )
            ).all()
            if fid
        }
        parent_ids = {f.parent_id for f in folders if f.parent_id}
        leaf_empty = [f for f in folders if f.id not in used_folder_ids and f.id not in parent_ids]
        if not leaf_empty:
            break
        for f in leaf_empty:
            session.delete(f)
            removed += 1
        session.flush()
    return removed


def rebuild_kb_in_links(session: Session, knowledge_base_id: str) -> None:
    """Recompute in_links and out_links for every WikiPage in the knowledge base."""
    pages = list(
        session.scalars(
            select(WikiPage).where(WikiPage.knowledge_base_id == knowledge_base_id)
        ).all()
    )
    known = {p.slug for p in pages}
    inbound: dict[str, list[str]] = {p.slug: [] for p in pages}
    for page in pages:
        outs = [s for s in extract_out_links(page.content, self_slug=page.slug) if s in known]
        page.out_links = outs
        for target in outs:
            inbound[target].append(page.slug)
    for page in pages:
        page.in_links = sorted(dict.fromkeys(inbound.get(page.slug, [])))
    session.flush()


def edit_page(
    session: Session,
    *,
    page_id: str,
    knowledge_base_id: str,
    expected_version: int,
    title: str,
    content: str,
    is_human: bool = True,
    summary: str | None = None,
    evidence_refs: list | None = None,
    source_refs: list | None = None,
    chunk_refs: list | None = None,
    aliases: list | None = None,
    edit_source: str | None = None,
    allow_shrink: bool = False,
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

    if not is_human and not allow_shrink:
        old_rows = _count_table_rows(page.content)
        new_rows = _count_table_rows(content)
        if old_rows >= 4 and new_rows * 2 < old_rows:
            raise WikiShrinkGuardError("Machine rewrite dropped too many Markdown table rows")

    next_summary = summary if summary is not None else page.summary
    next_evidence = evidence_refs if evidence_refs is not None else page.evidence_refs
    next_sources = source_refs if source_refs is not None else page.source_refs
    next_chunks = chunk_refs if chunk_refs is not None else page.chunk_refs
    next_aliases = aliases if aliases is not None else page.aliases
    next_out_links = extract_out_links(content, self_slug=page.slug)

    if (
        page.title == title
        and page.content == content
        and next_summary == page.summary
        and next_evidence == page.evidence_refs
        and next_sources == page.source_refs
        and next_chunks == page.chunk_refs
        and next_aliases == page.aliases
    ):
        return page

    # Protect human-edited pages from silent auto-overwrites by marking pending_review.
    next_status = page.status
    next_human_edited = page.human_edited or is_human
    if not is_human and page.human_edited:
        next_status = "pending_review"
    next_edit_source = edit_source or ("user" if is_human else "pipeline")

    result = cast(
        CursorResult[Any],
        session.execute(
            update(WikiPage)
            .where(
                WikiPage.id == page_id,
                WikiPage.knowledge_base_id == knowledge_base_id,
                WikiPage.version == expected_version,
            )
            .values(
                title=title,
                summary=next_summary,
                content=content,
                version=expected_version + 1,
                evidence_refs=next_evidence,
                source_refs=next_sources,
                chunk_refs=next_chunks,
                aliases=next_aliases,
                out_links=next_out_links,
                status=next_status,
                human_edited=next_human_edited,
                last_edit_source=next_edit_source,
            )
            .execution_options(synchronize_session=False)
        ),
    )
    if result.rowcount != 1:
        raise WikiConflictError("Wiki page version conflict")
    session.add(
        WikiRevision(
            page_id=page.id,
            version=expected_version,
            title=page.title,
            page_type=page.page_type,
            summary=page.summary,
            content=page.content,
            evidence_refs=list(page.evidence_refs or []),
            edit_source=page.last_edit_source or "pipeline",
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
        summary=rev.summary,
        content=rev.content,
        evidence_refs=list(rev.evidence_refs or []),
        is_human=True,
        edit_source="revert",
        allow_shrink=True,
    )


def list_revisions(
    session: Session,
    *,
    page_id: str,
    knowledge_base_id: str,
) -> list[dict[str, Any]]:
    page = session.scalar(
        select(WikiPage).where(
            WikiPage.id == page_id, WikiPage.knowledge_base_id == knowledge_base_id
        )
    )
    if page is None:
        raise LookupError("Wiki page not found")
    revs = list(
        session.scalars(
            select(WikiRevision)
            .where(WikiRevision.page_id == page_id)
            .order_by(WikiRevision.version.desc())
        ).all()
    )
    items: list[dict[str, Any]] = [
        {
            "version": page.version,
            "title": page.title,
            "summary": page.summary,
            "edit_source": page.last_edit_source,
            "is_current": True,
            "created_at": page.updated_at.isoformat() if page.updated_at else None,
        }
    ]
    for rev in revs:
        items.append(
            {
                "version": rev.version,
                "title": rev.title,
                "summary": rev.summary,
                "edit_source": rev.edit_source,
                "is_current": False,
                "created_at": rev.created_at.isoformat() if rev.created_at else None,
            }
        )
    return items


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
