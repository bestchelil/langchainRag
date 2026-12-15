"""Auto-Wiki [[slug]] 双向内链解析与交叉链接注入服务。"""

from __future__ import annotations

import re
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.db.wiki_models import WikiPage

_CODE_OR_LINK_RE = re.compile(
    r"(```[\s\S]*?```|`[^`\n]+`|\[\[[^\]]+\]\]|\[[^\]]+\]\([^)]+\))"
)
_WIKI_LINK_RE = re.compile(r"\[\[([^\[\]|#\n]+?)(?:#[^\[\]|\n]*)?(?:\|([^\[\]\n]+))?\]\]")


def extract_wiki_links(content: str) -> list[str]:
    """提取正文中非代码块区域的 [[slug]] 链接目标，去重保序。"""
    if not content:
        return []
    links: list[str] = []
    seen: set[str] = set()
    in_fence = False
    for line in content.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        for match in _WIKI_LINK_RE.finditer(line):
            target = match.group(1).strip().lower()
            if target and target not in seen:
                seen.add(target)
                links.append(target)
    return links


def strip_broken_links(content: str, valid_slugs: set[str]) -> str:
    """将指向不存在 slug 的 [[missing|label]] 安全降级为普通文本。"""
    if not content:
        return content

    def _replace(match: re.Match[str]) -> str:
        target = match.group(1).strip().lower()
        label = (match.group(2) or match.group(1)).strip()
        if target in valid_slugs:
            return match.group(0)
        return label

    segments = re.split(r"(```[\s\S]*?```|`[^`\n]+`)", content)
    for idx, seg in enumerate(segments):
        if seg.startswith("`"):
            continue
        segments[idx] = _WIKI_LINK_RE.sub(_replace, seg)
    return "".join(segments)


def linkify_content(
    content: str,
    *,
    self_slug: str,
    candidates: Sequence[tuple[str, str, Sequence[str]]],
) -> str:
    """为正文首次提及的其他页面标题或别名注入 [[slug]] 交叉引用，跳过代码块。"""
    if not content or not candidates:
        return content

    term_to_slug: list[tuple[str, str]] = []
    for target_slug, title, aliases in candidates:
        if target_slug == self_slug:
            continue
        for term in [title, *aliases]:
            clean = term.strip()
            if len(clean) >= 2:
                term_to_slug.append((clean, target_slug))

    # 优先匹配较长词条，避免短词抢占长词前缀
    term_to_slug.sort(key=lambda item: len(item[0]), reverse=True)
    if not term_to_slug:
        return content

    linked_targets: set[str] = set(extract_wiki_links(content))
    segments = _CODE_OR_LINK_RE.split(content)

    for idx, seg in enumerate(segments):
        if not seg or _CODE_OR_LINK_RE.fullmatch(seg):
            continue
        updated = seg
        for term, target_slug in term_to_slug:
            if target_slug in linked_targets:
                continue
            pattern = re.compile(re.escape(term))
            if pattern.search(updated):
                updated = pattern.sub(f"[[{target_slug}]]", updated, count=1)
                linked_targets.add(target_slug)
        segments[idx] = updated

    return "".join(segments)


def rebuild_kb_links(
    session: Session,
    *,
    knowledge_base_id: str,
    apply_linkify: bool = False,
) -> int:
    """重算整个知识库 Wiki 页面的 out_links 与 in_links，返回更新页数。"""
    pages = list(
        session.scalars(
            select(WikiPage).where(WikiPage.knowledge_base_id == knowledge_base_id)
        ).all()
    )
    if not pages:
        return 0

    candidates = [
        (p.slug, p.title, list(p.aliases or []))
        for p in pages
        if p.page_type != "index"
    ]
    valid_slugs = {p.slug for p in pages}
    changed = 0

    out_map: dict[str, list[str]] = {}
    in_map: dict[str, list[str]] = {p.slug: [] for p in pages}

    for p in pages:
        new_content = p.content
        if apply_linkify and p.page_type != "index":
            new_content = linkify_content(
                p.content,
                self_slug=p.slug,
                candidates=candidates,
            )
            if new_content != p.content:
                p.content = new_content
                changed += 1
        raw_out = [slug for slug in extract_wiki_links(new_content) if slug != p.slug]
        out_map[p.slug] = raw_out
        for target in raw_out:
            if target in valid_slugs and p.slug not in in_map[target]:
                in_map[target].append(p.slug)

    for p in pages:
        new_out = out_map.get(p.slug, [])
        new_in = in_map.get(p.slug, [])
        if list(p.out_links or []) != new_out or list(p.in_links or []) != new_in:
            p.out_links = new_out
            p.in_links = new_in
            changed += 1

    session.flush()
    return changed
