"""Auto-Wiki [[slug]] 双向内链解析与安全交叉链接注入服务。"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.db.wiki_models import WikiPage

# 保护区域：闭合围栏代码块、行内代码、[[wiki]] 链接与 [text](url) 链接
_CODE_OR_LINK_RE = re.compile(
    r"(```[\s\S]*?```|`[^`\n]+`|\[\[[^\]]+\]\]|\[[^\]]+\]\([^)]+\))"
)
_WIKI_LINK_RE = re.compile(r"\[\[([^\[\]|#\n]+?)(?:#[^\[\]|\n]*)?(?:\|([^\[\]\n]+))?\]\]")
_HEADING_LINE_RE = re.compile(r"^\s{0,3}#{1,6}\s")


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


def _is_ascii_word_char(ch: str) -> bool:
    return ("a" <= ch <= "z") or ("A" <= ch <= "Z") or ("0" <= ch <= "9") or ch == "_"


def _build_term_pattern(term: str) -> str:
    """构造带 ASCII 词边界约束的字面匹配正则，避免 O[[led]] / [[spi]]L / [[iic]]_ 截断。"""
    escaped = re.escape(term)
    prefix = r"(?<![A-Za-z0-9_])" if _is_ascii_word_char(term[0]) else ""
    suffix = r"(?![A-Za-z0-9_])" if _is_ascii_word_char(term[-1]) else ""
    return f"{prefix}{escaped}{suffix}"


def _format_wiki_link(target_slug: str, matched_text: str) -> str:
    """与目标 slug 完全一致时使用 [[slug]]，否则保留原大小写/别名 [[slug|原文]]。"""
    if matched_text.strip() == target_slug.strip():
        return f"[[{target_slug}]]"
    return f"[[{target_slug}|{matched_text}]]"


def linkify_content(
    content: str,
    *,
    self_slug: str,
    candidates: Sequence[tuple[str, str, Sequence[str]]],
    ambiguous_terms: set[str] | None = None,
) -> str:
    """为正文首次提及的其他页面标题或别名注入 [[slug|原文]] 交叉引用。

    安全规则：
    - 跳过闭合与未闭合围栏代码块、行内代码、Markdown 标题行、已有 [[...]] 与 Markdown 链接；
    - 单遍非重叠正则替换，杜绝嵌套 [[[[...]]]]；
    - ASCII 起止词条施加词边界，杜绝词内截断（如 OLED -> O[[led]]）；
    - 自动跳过跨页歧义别名（ambiguous_terms）。
    """
    if not content or not candidates:
        return content

    blocked_terms = {t.strip().lower() for t in (ambiguous_terms or set()) if t and t.strip()}
    term_map: dict[str, str] = {}
    for target_slug, title, aliases in candidates:
        if target_slug == self_slug:
            continue
        for term in [title, *aliases]:
            clean = (term or "").strip()
            if len(clean) < 2:
                continue
            low = clean.lower()
            if low in blocked_terms:
                continue
            if clean not in term_map:
                term_map[clean] = target_slug

    if not term_map:
        return content

    # 按长度降序单遍编译，保证长词优先且永不二次改写已插入的 [[...]]
    ordered_terms = sorted(term_map.keys(), key=len, reverse=True)
    combined_re = re.compile("|".join(_build_term_pattern(t) for t in ordered_terms))
    linked_targets: set[str] = set(extract_wiki_links(content))

    def _replace_match(match: re.Match[str]) -> str:
        matched = match.group(0)
        target_slug = term_map.get(matched)
        if not target_slug or target_slug in linked_targets:
            return matched
        linked_targets.add(target_slug)
        return _format_wiki_link(target_slug, matched)

    out_lines: list[str] = []
    in_fence = False
    for line in content.splitlines(keepends=True):
        stripped = line.lstrip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            out_lines.append(line)
            continue
        if in_fence or _HEADING_LINE_RE.match(line):
            out_lines.append(line)
            continue
        segments = _CODE_OR_LINK_RE.split(line)
        for idx, seg in enumerate(segments):
            if not seg or _CODE_OR_LINK_RE.fullmatch(seg):
                continue
            segments[idx] = combined_re.sub(_replace_match, seg)
        out_lines.append("".join(segments))

    return "".join(out_lines)


def _find_ambiguous_terms(pages: Sequence[WikiPage]) -> set[str]:
    """收集跨多个页面共享的歧义标题/别名（小写），在自动插链时跳过。"""
    owners: dict[str, set[str]] = defaultdict(set)
    for p in pages:
        if p.page_type == "index":
            continue
        for term in [p.title, *(p.aliases or [])]:
            clean = (term or "").strip().lower()
            if len(clean) >= 2:
                owners[clean].add(p.slug)
    return {term for term, slugs in owners.items() if len(slugs) > 1}


def rebuild_kb_links(
    session: Session,
    *,
    knowledge_base_id: str,
    apply_linkify: bool = False,
) -> int:
    """重算整个知识库 Wiki 页面的 out_links 与 in_links，返回去重后的更新页数。"""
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
    ambiguous_terms = _find_ambiguous_terms(pages)
    valid_slugs = {p.slug for p in pages}
    touched_pages: set[str] = set()

    out_map: dict[str, list[str]] = {}
    in_map: dict[str, list[str]] = {p.slug: [] for p in pages}

    for p in pages:
        new_content = p.content
        if apply_linkify and p.page_type != "index":
            new_content = linkify_content(
                p.content,
                self_slug=p.slug,
                candidates=candidates,
                ambiguous_terms=ambiguous_terms,
            )
            if new_content != p.content:
                p.content = new_content
                touched_pages.add(p.slug)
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
            touched_pages.add(p.slug)

    session.flush()
    return len(touched_pages)
