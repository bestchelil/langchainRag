"""Auto-Wiki 页面与三级目录存储服务（乐观锁、版本快照、Diff、回滚与缩水防护）。"""

from __future__ import annotations

import difflib
import hashlib
import re
from collections.abc import Sequence
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from backend.app.services.wiki.evidence import (
    load_page_evidence_chunks,
    load_pages_evidence_refs,
    sync_page_evidence,
)
from backend.db.wiki_models import WikiFolder, WikiPage, WikiPageEvidence, WikiPageRevision

_SLUG_INVALID_RE = re.compile(r"[^\w\u4e00-\u9fff-]+")
_MULTI_DASH_RE = re.compile(r"-{2,}")


class WikiConflictError(RuntimeError):
    """乐观锁版本号不匹配或唯一键冲突（HTTP 409）。"""


class WikiShrinkGuardError(RuntimeError):
    """自动化流水线企图大幅缩水覆盖既有详实页面内容（HTTP 422）。"""


def slugify(text: str) -> str:
    """生成规范化的 URL/内链友好 slug（支持中英文混合）。"""
    raw = text.strip().lower()
    cleaned = _SLUG_INVALID_RE.sub("-", raw)
    cleaned = _MULTI_DASH_RE.sub("-", cleaned).strip("-_")
    if cleaned:
        return cleaned[:240]
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
    return f"page-{digest}"


def _record_revision(session: Session, page: WikiPage, *, edit_source: str) -> None:
    session.add(
        WikiPageRevision(
            knowledge_base_id=page.knowledge_base_id,
            page_id=page.id,
            version=page.version,
            title=page.title,
            page_type=page.page_type,
            summary=page.summary or "",
            content=page.content,
            edit_source=edit_source,
        )
    )


def compute_folder_category_path(
    session: Session,
    *,
    knowledge_base_id: str,
    folder_id: str | None,
) -> list[str]:
    if not folder_id:
        return []
    path: list[str] = []
    cur_id: str | None = folder_id
    visited: set[str] = set()
    while cur_id and cur_id not in visited and len(path) < 3:
        visited.add(cur_id)
        folder = session.scalar(
            select(WikiFolder).where(
                WikiFolder.id == cur_id,
                WikiFolder.knowledge_base_id == knowledge_base_id,
            )
        )
        if folder is None:
            break
        path.append(folder.name)
        cur_id = folder.parent_id
    path.reverse()
    return path


def ensure_folder_chain(
    session: Session,
    *,
    knowledge_base_id: str,
    path_labels: Sequence[str],
) -> WikiFolder:
    """按路径标签幂等创建最多 3 级的层级目录并返回末级目录对象。"""
    labels = [lbl.strip()[:120] for lbl in path_labels if lbl and lbl.strip()]
    if not labels:
        raise ValueError("目录路径不能为空")
    if len(labels) > 3:
        raise ValueError("Wiki 目录深度不能超过 3 级")

    parent_id: str | None = None
    last_folder: WikiFolder | None = None
    slug_parts: list[str] = []

    for depth, label in enumerate(labels, start=1):
        slug_parts.append(slugify(label))
        folder_slug = "/".join(slug_parts)[:255]
        existing = session.scalar(
            select(WikiFolder).where(
                WikiFolder.knowledge_base_id == knowledge_base_id,
                WikiFolder.slug == folder_slug,
            )
        )
        if existing is None:
            existing = WikiFolder(
                knowledge_base_id=knowledge_base_id,
                parent_id=parent_id,
                name=label,
                slug=folder_slug,
                depth=depth,
            )
            session.add(existing)
            session.flush()
        parent_id = existing.id
        last_folder = existing

    assert last_folder is not None
    return last_folder


def list_folders(session: Session, *, knowledge_base_id: str) -> list[WikiFolder]:
    return list(
        session.scalars(
            select(WikiFolder)
            .where(WikiFolder.knowledge_base_id == knowledge_base_id)
            .order_by(WikiFolder.depth.asc(), WikiFolder.slug.asc())
        ).all()
    )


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
        raise LookupError("Wiki 页面不存在")
    if folder_id is not None:
        folder = session.scalar(
            select(WikiFolder).where(
                WikiFolder.id == folder_id,
                WikiFolder.knowledge_base_id == knowledge_base_id,
            )
        )
        if folder is None:
            raise LookupError("目标目录不存在")
    page.folder_id = folder_id
    page.category_path = compute_folder_category_path(
        session, knowledge_base_id=knowledge_base_id, folder_id=folder_id
    )
    session.flush()
    return page


def delete_folder(
    session: Session,
    *,
    knowledge_base_id: str,
    folder_id: str,
) -> bool:
    target = session.scalar(
        select(WikiFolder).where(
            WikiFolder.id == folder_id,
            WikiFolder.knowledge_base_id == knowledge_base_id,
        )
    )
    if target is None:
        return False

    all_folders = list_folders(session, knowledge_base_id=knowledge_base_id)
    children_by_parent: dict[str | None, list[str]] = {}
    for f in all_folders:
        children_by_parent.setdefault(f.parent_id, []).append(f.id)

    to_delete: list[str] = [target.id]
    idx = 0
    while idx < len(to_delete):
        cur = to_delete[idx]
        idx += 1
        to_delete.extend(children_by_parent.get(cur, []))

    session.execute(
        update(WikiPage)
        .where(
            WikiPage.knowledge_base_id == knowledge_base_id,
            WikiPage.folder_id.in_(to_delete),
        )
        .values(folder_id=None, category_path=[])
    )
    session.execute(
        delete(WikiFolder).where(
            WikiFolder.knowledge_base_id == knowledge_base_id,
            WikiFolder.id.in_(to_delete),
        )
    )
    session.flush()
    return True


def create_page(
    session: Session,
    *,
    knowledge_base_id: str,
    title: str,
    content: str,
    slug: str | None = None,
    page_type: str = "concept",
    summary: str = "",
    folder_id: str | None = None,
    aliases: Sequence[str] = (),
    edit_source: str = "human",
    status: str = "draft",
    chunk_ids: Sequence[str] = (),
    default_entity_id: str | None = None,
) -> WikiPage:
    clean_title = title.strip()[:512]
    if not clean_title:
        raise ValueError("页面标题不能为空")
    clean_content = content.strip()
    if not clean_content:
        raise ValueError("页面正文不能为空")

    resolved_slug = slugify(slug or clean_title)
    existing = session.scalar(
        select(WikiPage).where(
            WikiPage.knowledge_base_id == knowledge_base_id,
            WikiPage.slug == resolved_slug,
        )
    )
    if existing is not None:
        raise WikiConflictError(f"Slug 已存在: {resolved_slug}")

    cat_path = compute_folder_category_path(
        session, knowledge_base_id=knowledge_base_id, folder_id=folder_id
    )
    page = WikiPage(
        knowledge_base_id=knowledge_base_id,
        slug=resolved_slug,
        title=clean_title,
        page_type=page_type,
        summary=summary.strip()[:1000],
        content=clean_content,
        version=1,
        status=status,
        published_version=1 if status == "published" else None,
        human_edited=(edit_source == "human"),
        last_edit_source=edit_source,
        folder_id=folder_id,
        category_path=cat_path,
        aliases=[a.strip()[:120] for a in aliases if a and a.strip()],
        in_links=[],
        out_links=[],
    )
    session.add(page)
    session.flush()
    _record_revision(session, page, edit_source=edit_source)
    if chunk_ids:
        sync_page_evidence(
            session,
            knowledge_base_id=knowledge_base_id,
            page_id=page.id,
            chunk_ids=chunk_ids,
            default_entity_id=default_entity_id,
        )
    session.flush()
    return page


def edit_page(
    session: Session,
    *,
    knowledge_base_id: str,
    page_id: str,
    expected_version: int,
    title: str,
    content: str,
    summary: str | None = None,
    aliases: Sequence[str] | None = None,
    edit_source: str = "human",
    status: str | None = None,
) -> WikiPage:
    page = session.scalar(
        select(WikiPage).where(
            WikiPage.id == page_id,
            WikiPage.knowledge_base_id == knowledge_base_id,
        )
    )
    if page is None:
        raise LookupError("Wiki 页面不存在")
    if page.version != expected_version:
        raise WikiConflictError(
            f"版本冲突：期望版本 {expected_version}，当前版本 {page.version}"
        )

    new_content = content.strip()
    if not new_content:
        raise ValueError("页面正文不能为空")

    if (
        edit_source == "pipeline"
        and len(page.content or "") >= 300
        and len(new_content) < int(len(page.content) * 0.35)
    ):
        raise WikiShrinkGuardError("自动刷新内容过短，已触发缩水保护保留原内容")

    page.title = title.strip()[:512]
    page.content = new_content
    if summary is not None:
        page.summary = summary.strip()[:1000]
    if aliases is not None:
        page.aliases = [a.strip()[:120] for a in aliases if a and a.strip()]
    if edit_source == "human":
        page.human_edited = True
    page.last_edit_source = edit_source
    if status is not None:
        page.status = status
    elif edit_source == "human" and page.status == "stale":
        page.status = "draft"

    page.version += 1
    session.flush()
    _record_revision(session, page, edit_source=edit_source)
    session.flush()
    return page


def publish_page(
    session: Session,
    *,
    knowledge_base_id: str,
    page_id: str,
    expected_version: int,
) -> WikiPage:
    page = session.scalar(
        select(WikiPage).where(
            WikiPage.id == page_id,
            WikiPage.knowledge_base_id == knowledge_base_id,
        )
    )
    if page is None:
        raise LookupError("Wiki 页面不存在")
    if page.version != expected_version:
        raise WikiConflictError(
            f"版本冲突：期望版本 {expected_version}，当前版本 {page.version}"
        )
    page.status = "published"
    page.published_version = page.version
    session.flush()
    return page


def rollback_page(
    session: Session,
    *,
    knowledge_base_id: str,
    page_id: str,
    expected_version: int,
    target_version: int,
) -> WikiPage:
    page = session.scalar(
        select(WikiPage).where(
            WikiPage.id == page_id,
            WikiPage.knowledge_base_id == knowledge_base_id,
        )
    )
    if page is None:
        raise LookupError("Wiki 页面不存在")
    if page.version != expected_version:
        raise WikiConflictError(
            f"版本冲突：期望版本 {expected_version}，当前版本 {page.version}"
        )
    target_rev = session.scalar(
        select(WikiPageRevision).where(
            WikiPageRevision.page_id == page.id,
            WikiPageRevision.version == target_version,
        )
    )
    if target_rev is None:
        raise LookupError(f"目标历史版本 v{target_version} 不存在")

    page.title = target_rev.title
    page.summary = target_rev.summary
    page.content = target_rev.content
    page.page_type = target_rev.page_type
    page.last_edit_source = "rollback"
    page.human_edited = True
    page.version += 1
    session.flush()
    _record_revision(session, page, edit_source="rollback")
    session.flush()
    return page


def delete_page(
    session: Session,
    *,
    knowledge_base_id: str,
    page_id: str,
) -> bool:
    page = session.scalar(
        select(WikiPage).where(
            WikiPage.id == page_id,
            WikiPage.knowledge_base_id == knowledge_base_id,
        )
    )
    if page is None:
        return False
    session.execute(delete(WikiPageEvidence).where(WikiPageEvidence.page_id == page.id))
    session.execute(delete(WikiPageRevision).where(WikiPageRevision.page_id == page.id))
    session.delete(page)
    session.flush()
    return True


def list_revisions(
    session: Session,
    *,
    knowledge_base_id: str,
    page_id: str,
) -> list[WikiPageRevision]:
    return list(
        session.scalars(
            select(WikiPageRevision)
            .where(
                WikiPageRevision.knowledge_base_id == knowledge_base_id,
                WikiPageRevision.page_id == page_id,
            )
            .order_by(WikiPageRevision.version.desc())
        ).all()
    )


def diff_revisions(
    session: Session,
    *,
    knowledge_base_id: str,
    page_id: str,
    from_version: int,
    to_version: int,
) -> str:
    rev_a = session.scalar(
        select(WikiPageRevision).where(
            WikiPageRevision.knowledge_base_id == knowledge_base_id,
            WikiPageRevision.page_id == page_id,
            WikiPageRevision.version == from_version,
        )
    )
    rev_b = session.scalar(
        select(WikiPageRevision).where(
            WikiPageRevision.knowledge_base_id == knowledge_base_id,
            WikiPageRevision.page_id == page_id,
            WikiPageRevision.version == to_version,
        )
    )
    if rev_a is None or rev_b is None:
        raise LookupError("指定版本快照不存在")
    lines = list(
        difflib.unified_diff(
            rev_a.content.splitlines(),
            rev_b.content.splitlines(),
            fromfile=f"v{from_version}",
            tofile=f"v{to_version}",
            lineterm="",
        )
    )
    return "\n".join(lines)


def serialize_page_summary(
    page: WikiPage,
    *,
    source_refs: Sequence[str] = (),
    chunk_refs: Sequence[str] = (),
    evidence_refs: Sequence[dict[str, str]] = (),
) -> dict[str, Any]:
    return {
        "id": page.id,
        "knowledge_base_id": page.knowledge_base_id,
        "slug": page.slug,
        "title": page.title,
        "page_type": page.page_type,
        "summary": page.summary or "",
        "version": page.version,
        "status": page.status,
        "published_version": page.published_version,
        "human_edited": bool(page.human_edited),
        "last_edit_source": page.last_edit_source,
        "folder_id": page.folder_id,
        "category_path": list(page.category_path or []),
        "aliases": list(page.aliases or []),
        "in_links": list(page.in_links or []),
        "out_links": list(page.out_links or []),
        "source_refs": list(source_refs),
        "chunk_refs": list(chunk_refs),
        "evidence_refs": list(evidence_refs),
        "updated_at": page.updated_at.isoformat() if page.updated_at else None,
    }


def serialize_page_detail(
    session: Session,
    page: WikiPage,
) -> dict[str, Any]:
    refs_map = load_pages_evidence_refs(session, page_ids=[page.id])
    src_refs, chk_refs, ev_refs = refs_map.get(page.id, ([], [], []))
    ev_chunks = load_page_evidence_chunks(
        session, knowledge_base_id=page.knowledge_base_id, page_id=page.id
    )
    base = serialize_page_summary(
        page,
        source_refs=src_refs,
        chunk_refs=chk_refs,
        evidence_refs=ev_refs,
    )
    base["content"] = page.content
    base["evidence_chunks"] = ev_chunks
    return base


def serialize_folder(folder: WikiFolder) -> dict[str, Any]:
    return {
        "id": folder.id,
        "parent_id": folder.parent_id,
        "name": folder.name,
        "slug": folder.slug,
        "depth": folder.depth,
    }
