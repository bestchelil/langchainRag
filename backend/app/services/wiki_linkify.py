"""Wiki cross-link injection ported from WeKnora internal/application/service/wiki_linkify.go."""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class LinkRef:
    slug: str
    match_text: str


_FENCED_CODE_RE = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_WIKI_LINK_RE = re.compile(r"\[\[([^\]|]+)(?:\|[^\]]+)?\]\]")
_MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\([^)]+\)")


def _is_single_han_rune(text: str) -> bool:
    if len(text) != 1:
        return False
    cp = ord(text)
    return 0x4E00 <= cp <= 0x9FFF


def _is_ascii_word_char(ch: str) -> bool:
    return ch.isascii() and (ch.isalnum() or ch == "_")


def _has_ascii_letter_edge(text: str) -> bool:
    if not text:
        return False
    return (text[0].isascii() and text[0].isalpha()) or (
        text[-1].isascii() and text[-1].isalpha()
    )


def _compute_forbidden_spans(content: str) -> tuple[list[tuple[int, int]], set[str]]:
    spans: list[tuple[int, int]] = []
    used_slugs: set[str] = set()

    for pattern in (_FENCED_CODE_RE, _INLINE_CODE_RE, _MD_LINK_RE):
        for m in pattern.finditer(content):
            spans.append((m.start(), m.end()))

    for m in _WIKI_LINK_RE.finditer(content):
        spans.append((m.start(), m.end()))
        slug = m.group(1).strip()
        if slug:
            used_slugs.add(slug)

    spans.sort()
    return spans, used_slugs


def _in_forbidden(pos: int, end: int, spans: list[tuple[int, int]]) -> bool:
    for s_start, s_end in spans:
        if end > s_start and pos < s_end:
            return True
    return False


def _find_first_safe_match(
    haystack: str, needle: str, forbidden: list[tuple[int, int]]
) -> int:
    if not needle:
        return -1
    needs_boundary = _has_ascii_letter_edge(needle)
    start = 0
    while True:
        pos = haystack.find(needle, start)
        if pos < 0:
            return -1
        end = pos + len(needle)
        ok = not _in_forbidden(pos, end, forbidden)
        if ok and needs_boundary:
            if pos > 0 and _is_ascii_word_char(haystack[pos - 1]):
                ok = False
            if end < len(haystack) and _is_ascii_word_char(haystack[end]):
                ok = False
        if ok:
            return pos
        start = pos + 1


def linkify_content(
    content: str,
    refs: list[LinkRef],
    *,
    self_slug: str,
) -> tuple[str, bool]:
    """Inject [[slug|matchText]] cross-links, skipping code/existing links and single Han chars."""
    if not content or not refs:
        return content, False

    filtered = [
        r
        for r in refs
        if r.slug and r.match_text and r.slug != self_slug and not _is_single_han_rune(r.match_text)
    ]
    filtered.sort(key=lambda r: len(r.match_text), reverse=True)

    forbidden, used_slugs = _compute_forbidden_spans(content)
    changed = False

    for ref in filtered:
        if ref.slug in used_slugs:
            continue
        pos = _find_first_safe_match(content, ref.match_text, forbidden)
        if pos < 0:
            continue
        replacement = f"[[{ref.slug}|{ref.match_text}]]"
        orig_len = len(ref.match_text)
        delta = len(replacement) - orig_len
        content = content[:pos] + replacement + content[pos + orig_len :]
        forbidden = [
            (s + delta if s > pos else s, e + delta if e > pos else e)
            for s, e in forbidden
        ]
        forbidden.append((pos, pos + len(replacement)))
        forbidden.sort()
        used_slugs.add(ref.slug)
        changed = True

    return content, changed
