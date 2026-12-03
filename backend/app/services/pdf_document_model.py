"""Pure, evidence-constrained document graph for validated PDF bundle blocks."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field, replace
from hashlib import sha256
from itertools import pairwise

from .structured_chunker import Locator, StructuredBlock

Span = tuple[int, int]


@dataclass(frozen=True)
class Section:
    key: str
    number: str | None
    title: str
    level: int
    parent_key: str | None
    path: str
    start_order: int
    end_order: int  # Exclusive; includes descendants.


@dataclass(frozen=True)
class Atom:
    atom_id: str
    kind: str
    text: str
    sources: tuple[Locator, ...]
    units: tuple[Span, ...]
    repeat_context: str
    section_key: str
    title_path: tuple[str, ...]
    order: int
    attrs: dict
    flags: tuple[str, ...]


@dataclass(frozen=True)
class Edge:
    source_id: str
    target_id: str
    kind: str
    evidence: dict


@dataclass(frozen=True)
class DocumentGraph:
    atoms: tuple[Atom, ...]
    sections: tuple[Section, ...]
    edges: tuple[Edge, ...]


@dataclass(eq=False)
class _Draft:
    kind: str
    text: str
    sources: tuple[Locator, ...]
    section_key: str
    title_path: tuple[str, ...]
    attrs: dict = field(default_factory=dict)
    units: tuple[Span, ...] = ()
    repeat_context: str = ""
    flags: list[str] = field(default_factory=list)


_FRONT = "§front"
_FRONT_TITLE = "文档前言/封面"
_DOTTED = re.compile(r"\.{5,}\s*\d+$")
_NUMBER = r"\d+(?:\s*\.\s*\d+)*"
_CAPTION = re.compile(rf"^(图|表|fig(?:ure)?\.?)\s*({_NUMBER})(?!\s*\.\s*\d)", re.I)
_SECTION_NUMBER = re.compile(rf"^({_NUMBER})(?:\s|(?=[\u4e00-\u9fff]))")
_NUMBERED_ITEM = r"(?:\d+(?:\.[ \t]+|．[ \t]*)|[（(]\d+[）)])"
_LIST_START = re.compile(rf"^\s*({_NUMBERED_ITEM}|[①-⑳])")
_SUBTITLE = re.compile(rf"[。；：]\s*(?={_NUMBERED_ITEM})")
_END = re.compile(r"[。！？；：.!?;:…][”’）\)\]」』】]*$")
_SENTENCE = re.compile(r"[。！？；!?]+|\n|\.(?=\s|$)")
_EXPLICIT_REF = re.compile(rf"(?:如|见|参见|参考)\s*(图|表)\s*({_NUMBER})(?!\s*\.\s*\d)")
_BACK_REF = re.compile(r"^(?:由|从)?(?:上|该)(图|表)")
_FIG_LEAD = re.compile(r"(?:如下图|见下图|下图所示)[\s所示。！：:]*$")
_TAB_LEAD = re.compile(rf"(?:如下表|见下表|下表所示|(?:如|见)\s*表\s*{_NUMBER})[\s所示。！：:]*$")
_GENERIC_LEAD = re.compile(r"(?:如下所示|具体如下|如下|[：:])[\s。！：:]*$")
_TOL = 1.1


def _compact(text: str) -> str:
    return "".join(text.split())


def _digest(*parts: str) -> str:
    return sha256("\0".join(parts).encode()).hexdigest()[:24]


def _caption_number(text: str) -> tuple[str, str] | None:
    match = _CAPTION.match(text.strip())
    if match:
        return ("table" if match[1] == "表" else "figure", _compact(match[2]))
    return None


def _first(node: _Draft) -> Locator | None:
    return node.sources[0] if node.sources else None


def _last(node: _Draft) -> Locator | None:
    return node.sources[-1] if node.sources else None


def _box_gap(a: Locator | None, b: Locator | None) -> float | None:
    if a and b and a.page == b.page and a.bbox and b.bbox:
        return b.bbox[1] - a.bbox[3]
    return None


def _shift(sources: tuple[Locator, ...], delta: int) -> tuple[Locator, ...]:
    return tuple(
        replace(s, start=s.start + delta, end=s.end + delta)
        if s.start is not None and s.end is not None
        else s
        for s in sources
    )


def _slice(sources: tuple[Locator, ...], start: int, end: int) -> tuple[Locator, ...]:
    result = []
    for source in sources:
        if source.start is None or source.end is None:
            result.append(source)
            continue
        lo, hi = max(start, source.start), min(end, source.end)
        if lo < hi:
            result.append(replace(source, start=lo - start, end=hi - start))
    return tuple(result)


def _sentence_units(text: str) -> tuple[Span, ...]:
    # Do not split punctuation inside quoted or bracketed text.
    closers = {
        "（": "）",
        "(": ")",
        "[": "]",
        "【": "】",
        "“": "”",
        "‘": "’",
        "「": "」",
        "『": "』",
        '"': '"',
    }
    stack: list[str] = []
    cuts = {match.end() - 1 for match in _SENTENCE.finditer(text)}
    units = []
    start = 0
    for i, char in enumerate(text):
        if stack and char == stack[-1]:
            stack.pop()
        elif char in closers:
            stack.append(closers[char])
        elif not stack and i in cuts:
            units.append((start, i + 1))
            start = i + 1
    if start < len(text):
        units.append((start, len(text)))
    return tuple(units)


def _join(target: _Draft, other: _Draft, *, separator: str) -> None:
    target.sources += _shift(other.sources, len(target.text) + len(separator))
    target.text += separator + other.text
    keys = (*target.attrs.get("block_keys", (target.attrs["block_key"],)), other.attrs["block_key"])
    target.attrs["block_keys"] = tuple(dict.fromkeys(keys))


def _role(block: StructuredBlock) -> str:
    return block.metadata.get("role", block.kind)


def _is_repeated_banner(block: StructuredBlock, bands: dict[str, list[Locator]]) -> bool:
    if _role(block) != "banner" or not block.sources or not block.sources[0].bbox:
        return False
    bbox = block.sources[0].bbox
    return (
        len(
            {
                loc.page
                for loc in bands[_compact(block.text)]
                if abs(loc.bbox[1] - bbox[1]) <= 3 and abs(loc.bbox[3] - bbox[3]) <= 3
            }
        )
        >= 3
    )


def _mini_contents(blocks: Sequence[StructuredBlock]) -> set[int]:
    """Find chapter-opening outline runs, not ordinary numbered paragraphs."""
    heading_titles = {_compact(b.text) for b in blocks if _role(b) == "heading"}
    heading_numbers = {
        _compact(m[1])
        for b in blocks
        if _role(b) == "heading"
        if (m := _SECTION_NUMBER.match(b.text.strip()))
    }
    result = set()
    i = 0
    while i < len(blocks):
        block = blocks[i]
        if (
            _role(block) != "paragraph"
            or not block.sources
            or not re.search(r"(?:小节|章节)[：:]$", block.text.rstrip())
        ):
            i += 1
            continue
        page = block.sources[0].page
        j = i + 1
        exact = 0
        previous = None
        while j < len(blocks):
            candidate = blocks[j]
            text = candidate.text.strip()
            if (
                _role(candidate) != "paragraph"
                or not candidate.sources
                or candidate.sources[0].page != page
                or len(text) > 64
                or re.search(r"[。！？；：]", text)
            ):
                break
            match = _SECTION_NUMBER.match(text)
            if not match:
                break
            number = _compact(match[1])
            parts = tuple(map(int, number.split(".")))
            if len(parts) < 2 or number not in heading_numbers:
                break
            if previous is not None and parts != (*previous[:-1], previous[-1] + 1):
                break
            previous = parts
            exact += candidate.metadata.get("toc_match") is True or _compact(text) in heading_titles
            j += 1
        if exact >= 5 and j < len(blocks) and _role(blocks[j]) == "heading":
            result.update(range(i + 1, j))
        i = j
    return result


def _drafts(
    blocks: Sequence[StructuredBlock], document_key: str
) -> tuple[list[_Draft], list[Section]]:
    bands: dict[str, list[Locator]] = defaultdict(list)
    dotted_pages: Counter[int] = Counter()
    for block in blocks:
        if block.sources:
            loc = block.sources[0]
            if _role(block) == "banner" and loc.bbox:
                bands[_compact(block.text)].append(loc)
            if _role(block) == "paragraph" and _DOTTED.search(block.text.rstrip()):
                dotted_pages[loc.page] += 1

    sections = [Section(_FRONT, None, _FRONT_TITLE, 0, None, _FRONT_TITLE, 0, 0)]
    counts: Counter[str] = Counter()
    stack: list[Section] = []
    drafts: list[_Draft] = []
    mini_contents = _mini_contents(blocks)
    for index, block in enumerate(blocks):
        role = _role(block)
        attrs = {**block.metadata, "block_key": block.key}
        if role == "heading":
            level = attrs.get("level", len(block.title_path) or 1)
            while stack and stack[-1].level >= level:
                stack.pop()
            fingerprint = _digest(
                document_key, stack[-1].key if stack else "", _compact(block.text)
            )
            counts[fingerprint] += 1
            number = _SECTION_NUMBER.match(block.text.strip())
            path = " / ".join([*(s.title for s in stack), block.text])
            section = Section(
                f"section:{fingerprint}:{counts[fingerprint]}",
                _compact(number[1]) if number else None,
                block.text,
                level,
                stack[-1].key if stack else None,
                path,
                0,
                0,
            )
            stack.append(section)
            sections.append(section)
            if section.number:
                attrs["number"] = section.number
        kind = {"image": "figure", "heading": "prose"}.get(block.kind, block.kind)
        page = block.sources[0].page if block.sources else 0
        flags = []
        if attrs.get("repeating_decor") is True or _is_repeated_banner(block, bands):  # R1
            kind = "decor"
            flags.append("repeating_decor")
        elif index in mini_contents or (
            role in ("paragraph", "prose")
            and (not stack or dotted_pages[page] >= 5)
            and (_DOTTED.search(block.text.rstrip()) or attrs.get("toc_match") is True)
        ):  # R2
            kind = "toc"
        elif kind == "prose" and role != "heading" and _LIST_START.match(block.text):
            kind = "listitem"
        node = _Draft(
            kind,
            block.text,
            block.sources,
            stack[-1].key if stack else _FRONT,
            tuple(s.title for s in stack) if stack else (_FRONT_TITLE,),
            attrs,
            block.units,
            block.repeat_context,
            flags,
        )
        if (
            kind == "toc"
            and drafts
            and drafts[-1].kind == "toc"
            and drafts[-1].section_key == node.section_key
        ):
            _join(drafts[-1], node, separator="\n")
            continue
        # Split run-in subtitles, but not an entire run of inline enumerations in prose.
        match = (
            _SUBTITLE.search(node.text)
            if kind == "prose" and role in ("paragraph", "prose")
            else None
        )
        if match and not _SUBTITLE.search(node.text, match.end()):  # R3
            text = node.text
            sources = node.sources
            end = len(text[: match.end()].rstrip())
            node.text, node.sources, node.units = text[:end], _slice(sources, 0, end), ()
            drafts.append(node)
            node = _Draft(
                "listitem",
                text[match.end() :],
                _slice(sources, match.end(), len(text)),
                node.section_key,
                node.title_path,
                {**attrs, "source_char_span": (match.end(), len(text))},
                flags=["split_subtitle"],
            )
        drafts.append(node)
    return drafts, sections


def _can_merge(left: _Draft, right: _Draft) -> str | None:
    if (
        left.kind != "prose"
        or right.kind != "prose"
        or left.section_key != right.section_key
        or left.attrs.get("role") not in (None, "paragraph")
        or right.attrs.get("role") not in (None, "paragraph")
        or min(len(left.text.strip()), len(right.text.strip())) <= 12
        or _END.search(left.text.rstrip())
        or _LIST_START.match(right.text)
        or re.match(r"^\s*\d", right.text)
        or _BACK_REF.match(right.text.lstrip())
    ):
        return None
    a, b = _last(left), _first(right)
    if not a or not b or not a.bbox or not b.bbox or abs(a.bbox[0] - b.bbox[0]) > 12:
        return None
    gap = _box_gap(a, b)
    if gap is not None and 0 <= gap <= 6:  # R4
        return "merged_fragment"
    # No inferred page dimensions: only merge across pages if the actual bottom
    # and top margins are supported by the input, and the line does not indent.
    height = left.attrs.get("page_height")
    if (
        b.page == a.page + 1
        and type(height) in (float, int)
        and 0 <= height - a.bbox[3] <= 72
        and 0 <= b.bbox[1] <= 96
        and b.bbox[0] <= a.bbox[0] + 2
        and not right.text[0].isspace()
    ):
        return "cross_page_continuation"  # R5
    return None


def _merge_fragments(drafts: list[_Draft]) -> list[_Draft]:
    result: list[_Draft] = []
    for node in drafts:
        reason = _can_merge(result[-1], node) if result else None
        if reason:
            previous = result[-1]
            a, b = _last(previous), _first(node)
            # No inserted space at CJK boundaries; do not join adjacent Latin words.
            tail, head = previous.text[-1], node.text[0]
            separator = (
                " "
                if tail.isascii() and head.isascii() and tail.isalnum() and head.isalnum()
                else ""
            )
            if reason == "cross_page_continuation":
                shifted = _shift((b,), len(previous.text) + len(separator))[0]
                previous.attrs["cross_page_seams"] = (
                    *previous.attrs.get("cross_page_seams", ()),
                    _seam(a, shifted),
                )
                if "cross_page_continuation" not in previous.flags:
                    previous.flags.append("cross_page_continuation")
            if "merged_fragment" not in previous.flags:
                previous.flags.append("merged_fragment")
            _join(previous, node, separator=separator)
            previous.units = ()
        else:
            result.append(node)
    return result


def _seam(a: Locator, b: Locator) -> dict:
    return {
        "from_page": a.page,
        "to_page": b.page,
        "from_source": asdict(a),
        "to_source": asdict(b),
    }


def _fits(a: Locator | None, b: Locator | None, max_gap: float) -> bool:
    gap = _box_gap(a, b)
    return (
        gap is not None
        and -_TOL <= gap <= max_gap
        and a.bbox[0] <= (b.bbox[0] + b.bbox[2]) / 2 <= a.bbox[2]
    )


def _label(node: _Draft) -> bool:
    text = node.text.strip()
    return (
        node.kind == "prose"
        and node.attrs.get("role") == "paragraph"
        and 0 < len(text) <= 12
        and not re.search(r"[。！？；：.!?;:…]", text)
        and not _LIST_START.match(text)
        and _first(node) is not None
        and _first(node).bbox is not None
    )


def _label_under_image(node: _Draft, image: Locator | None) -> bool:
    if not _label(node) or image is None or image.bbox is None:
        return False
    loc = _first(node)
    return loc.page == image.page and all(
        (loc.bbox[i] >= image.bbox[i] - _TOL if i < 2 else loc.bbox[i] <= image.bbox[i] + _TOL)
        for i in range(4)
    )


def _caption_bindings(
    drafts: list[_Draft],
) -> tuple[list[tuple[_Draft, _Draft, str, dict]], set[_Draft]]:
    options: dict[_Draft, list[tuple[_Draft, str, list[_Draft]]]] = defaultdict(list)
    mentions: Counter[_Draft] = Counter()
    blocked: set[_Draft] = set()
    raster_candidates: dict[_Draft, list[_Draft]] = defaultdict(list)
    targets: list[tuple[int, _Draft]] = []
    edges = []
    for i, cap in enumerate(drafts):
        if cap.kind in ("figure", "table"):
            targets.append((i, cap))
        info = _caption_number(cap.text) if cap.kind == "caption" else None
        if info is None:
            continue
        cap.attrs["number"] = info[1]
        for j, node in targets:
            if node.kind != info[0] or node.section_key != cap.section_key:
                continue
            a, b = _last(node), _first(cap)
            if not _fits(a, b, 15 if node.kind == "figure" else 12):
                continue
            if node.kind == "figure":
                blocked.add(cap)  # Don't synthesize over a plausible raster placement.
                raster_candidates[cap].append(node)
            between = [
                x
                for x in drafts[j + 1 : i]
                if x.kind != "decor" and _first(x) and _first(x).page == b.page
            ]
            if node.kind == "table":
                expected = node.attrs.get("artifact_caption")
                proof = node.attrs.get("caption_source")
                if not expected or _compact(expected) != _compact(cap.text) or between:
                    continue
                if proof and (
                    proof["page"] != b.page
                    or any(abs(x - y) > _TOL for x, y in zip(proof["bbox"], b.bbox, strict=True))
                ):
                    continue
                method = "table_caption_source" if proof else "table_caption_text_and_geometry"
            else:
                if any(not _label_under_image(x, a) for x in between):
                    continue
                method = "figure_caption_geometry"
            options[node].append((cap, method, between))
            mentions[cap] += 1
    for target, candidates in options.items():
        if (
            len(candidates) != 1
            or mentions[candidates[0][0]] != 1
            or len(raster_candidates.get(candidates[0][0], ())) > 1
        ):
            target.flags.append("ambiguous_caption")
            for cap, _, _ in candidates:
                if "ambiguous_caption" not in cap.flags:
                    cap.flags.append("ambiguous_caption")
            continue
        cap, method, labels = candidates[0]
        _bind(target, cap, labels, method, edges)
    return edges, blocked


def _bind(
    target: _Draft,
    cap: _Draft,
    labels: list[_Draft],
    method: str,
    edges: list[tuple[_Draft, _Draft, str, dict]],
) -> None:
    target.attrs.update(caption=cap.text, number=cap.attrs["number"])
    cap.attrs["bound"] = True
    edges.append(
        (
            cap,
            target,
            "caption_of",
            {"rule": method, "text": cap.text, "source": asdict(_first(cap))},
        )
    )
    if target.kind == "figure":
        target.text = cap.text
        target.sources += cap.sources
    for label in labels:
        label.kind = "decor"
        label.flags.append("figure_text")
        edges.append(
            (
                label,
                target,
                "figure_text_of",
                {
                    "rule": "short_enclosed_text",
                    "text": label.text,
                    "source": asdict(_first(label)),
                },
            )
        )
    if labels:
        target.attrs["figure_text"] = tuple(label.text for label in labels)
        target.text += "\n图内文字: "
        for i, label in enumerate(labels):
            _join(target, label, separator=" / " if i else "")


def _synthetic_figures(
    drafts: list[_Draft], blocked: set[_Draft], edges: list[tuple[_Draft, _Draft, str, dict]]
) -> list[_Draft]:
    inserts: dict[_Draft, _Draft] = {}
    for i, cap in enumerate(drafts):
        if (
            cap.kind != "caption"
            or cap in blocked
            or cap.attrs.get("bound")
            or (_caption_number(cap.text) or (None,))[0] != "figure"
        ):
            continue
        b = _first(cap)
        if not b or not b.bbox:
            continue
        labels = []
        j = i - 1
        while (
            j >= 0
            and _label(drafts[j])
            and drafts[j].section_key == cap.section_key
            and _first(drafts[j]).page == b.page
        ):
            labels.append(drafts[j])
            j -= 1
        if j < 0:
            continue
        lead = drafts[j]
        a = _last(lead)
        gap = _box_gap(a, b)
        if (
            lead.section_key != cap.section_key
            or lead.kind not in ("prose", "listitem")
            or not _FIG_LEAD.search(lead.text.strip())
            or gap is None
            or not 36 <= gap <= 400
        ):
            continue
        labels.reverse()
        if any(
            _first(label).bbox[1] < a.bbox[3]
            or _first(label).bbox[3] > b.bbox[1]
            or _first(label).bbox[0] < a.bbox[0]
            or _first(label).bbox[2] > a.bbox[2]
            for label in labels
        ):
            continue
        fig = _Draft(
            "figure",
            "",
            (),
            cap.section_key,
            cap.title_path,
            {"block_key": cap.attrs["block_key"], "source": "synthetic"},
            flags=["synthetic_figure"],
        )
        # This represents extracted text evidence, never a verified visual region.
        _bind(fig, cap, labels, "orphan_figure_caption_and_local_text_band", edges)
        inserts[labels[0] if labels else cap] = fig
    result = []
    for node in drafts:
        if node in inserts:
            result.append(inserts[node])
        result.append(node)
    return result


def _visible(node: _Draft) -> bool:
    return node.kind not in ("decor", "toc") and not node.attrs.get("bound")


def _lead_evidence(lead: _Draft, target: _Draft) -> dict | None:
    if lead.kind not in ("prose", "listitem") or lead.attrs.get("role") == "heading":
        return None
    if target.kind not in ("code", "table", "figure"):
        return None
    a, b = _last(lead), _first(target)
    if not a or not b or not a.bbox or not b.bbox:
        return None
    gap = _box_gap(a, b)
    synthetic = target.attrs.get("source") == "synthetic"
    if not (gap is not None and -_TOL <= gap <= (400 if synthetic else 24)):
        height = lead.attrs.get("page_height")
        if not (
            b.page == a.page + 1
            and type(height) in (float, int)
            and 0 <= height - a.bbox[3] <= 72
            and 0 <= b.bbox[1] <= 96
        ):
            return None
    text = lead.text.strip()
    # The same artifact text can introduce multiple tables. Require the closest
    # eligible preceding source as well, rather than searching the whole section.
    expected = target.attrs.get("artifact_lead_in") if target.kind == "table" else None
    if expected and _compact(text).endswith(_compact(expected)):
        return {
            "rule": "table_artifact_lead_in",
            "text": expected,
            "from_page": a.page,
            "to_page": b.page,
        }
    if target.kind == "figure":
        rule = _FIG_LEAD
    elif target.kind == "table":
        rule = _TAB_LEAD
    elif not (_FIG_LEAD.search(text) or _TAB_LEAD.search(text)):
        rule = _GENERIC_LEAD
    else:
        return None
    if not rule.search(text):
        return None
    start = max((match.end() for match in re.finditer(r"[。！？；]", text[:-1])), default=0)
    return {
        "rule": "local_introducer",
        "text": text[start:].strip(),
        "from_page": a.page,
        "to_page": b.page,
    }


def _list_index(node: _Draft) -> tuple[str, int] | None:
    match = _LIST_START.match(node.text) if node.kind == "listitem" else None
    if not match:
        return None
    mark = match[1].strip()
    if len(mark) == 1 and "①" <= mark <= "⑳":
        return "circled", ord(mark) - ord("①") + 1
    digits = re.search(r"\d+", mark)
    return ("bracket" if mark[0] in "(（" else "dot", int(digits[0]))


def _local_relations(drafts: list[_Draft], edges: list[tuple[_Draft, _Draft, str, dict]]) -> None:
    targets: dict[tuple[str, str], list[_Draft]] = defaultdict(list)
    for node in drafts:
        if node.kind in ("figure", "table") and node.attrs.get("number"):
            targets[node.kind, node.attrs["number"]].append(node)
    for nodes in targets.values():
        if len(nodes) > 1:
            for node in nodes:
                node.flags.append("duplicate_number")

    previous = recent_object = group_anchor = None
    for node in drafts:
        if not _visible(node):
            continue
        if previous is not None and previous.section_key != node.section_key:
            previous = recent_object = group_anchor = None
        if previous is not None:
            edges.append((previous, node, "next_to", {"rule": "same_section_order"}))
            lead = _lead_evidence(previous, node)
            if lead:
                edges.append((previous, node, "lead_in_of", lead))
                node.attrs["lead_in"] = lead["text"]
            prior_index, index = _list_index(previous), _list_index(node)
            if prior_index and index and index == (prior_index[0], prior_index[1] + 1):
                if group_anchor is None:
                    group_anchor = previous
                    edges.append(
                        (
                            previous,
                            group_anchor,
                            "group_member",
                            {"rule": "consecutive_list_markers"},
                        )
                    )
                edges.append(
                    (node, group_anchor, "group_member", {"rule": "consecutive_list_markers"})
                )
            else:
                group_anchor = None
        if node.kind in ("figure", "table"):
            recent_object = node
        elif node.kind in ("prose", "listitem") and node.attrs.get("role") != "heading":
            match = _BACK_REF.match(node.text.lstrip())
            if (
                match
                and recent_object is not None
                and recent_object.kind == ("figure" if match[1] == "图" else "table")
            ):
                a, b = _last(recent_object), _first(node)
                # A figure may append label sources after the caption in canonical text order.
                if a and b and 0 <= b.page - a.page <= 1:
                    edges.append(
                        (
                            node,
                            recent_object,
                            "back_ref_to",
                            {"rule": "same_section_previous_object", "text": match[0]},
                        )
                    )
            seen = set()
            for ref in _EXPLICIT_REF.finditer(node.text):
                label = ("figure" if ref[1] == "图" else "table", _compact(ref[2]))
                if label in seen:
                    continue
                seen.add(label)
                options = targets.get(label, ())
                if len(options) > 1 and "ambiguous_number_ref" not in node.flags:
                    node.flags.append("ambiguous_number_ref")
                elif len(options) == 1:
                    edges.append(
                        (
                            node,
                            options[0],
                            "number_ref_to",
                            {"rule": "unique_explicit_number", "text": ref[0]},
                        )
                    )
        previous = node


def _continuity(node: _Draft) -> list[tuple[str, dict]]:
    if node.kind == "code" and node.attrs.get("continuity_id"):
        return [
            (
                "continues",
                {
                    "rule": "validated_code_chain",
                    "continuity_id": node.attrs["continuity_id"],
                    **_seam(a, b),
                },
            )
            for a, b in pairwise(node.sources)
            if b.page == a.page + 1
        ]
    if node.kind == "table":
        junction = node.attrs.get("continuity", {}).get("junction")
        if junction and len(node.sources) == 2:
            return [
                (
                    "continues",
                    {
                        "rule": "validated_table_junction",
                        **_seam(*node.sources),
                        "junction": junction,
                    },
                )
            ]
    return [
        ("cross_page_continuation", {"rule": "page_edge_prose_fragment", **seam})
        for seam in node.attrs.get("cross_page_seams", ())
    ]


def build_document_graph(blocks: Sequence[StructuredBlock], *, document_key: str) -> DocumentGraph:
    """Normalize validated bundle blocks in document order without disk or service access.

    For all evidence use ``load_structured_bundle(..., preserve_captions=True)``.
    Suppressed text still has atoms and provenance. Continuation edges are anchored
    on their logical atom; the edge evidence names the two physical source spans.
    """
    if not document_key.strip():
        raise ValueError("document_key must not be blank")
    drafts, sections = _drafts(blocks, document_key)
    drafts = _merge_fragments(drafts)
    relationships, blocked = _caption_bindings(drafts)
    drafts = _synthetic_figures(drafts, blocked, relationships)
    for node in drafts:
        caption = node.attrs.get("caption")
        if node.kind == "table":
            caption = caption or node.attrs.get("artifact_caption")
            if caption:
                node.attrs["caption"] = caption
        if node.kind in ("table", "figure") and caption and (info := _caption_number(caption)):
            node.attrs["number"] = info[1]
        if node.kind == "figure" and not caption:
            node.flags.append("caption_missing")
            loc = _first(node)
            node.text = f"未命名插图 p{loc.page}" if loc else "未命名插图"
    _local_relations(drafts, relationships)
    occurrences: Counter[tuple[str, str]] = Counter()
    ids = {}
    for node in drafts:
        # Asset/section information differentiates same-caption figures and
        # identical prose in different sections. Only true peers use a counter.
        fingerprint = _digest(
            document_key, node.section_key, node.kind, node.text, str(node.attrs.get("file", ""))
        )
        occurrences[node.kind, fingerprint] += 1
        ids[node] = f"{node.kind}:{fingerprint}:{occurrences[node.kind, fingerprint]}"
    edges = []
    for src, dst, kind, evidence in relationships:
        if kind == "group_member":
            src.attrs["group_id"] = ids[dst]
            evidence["group_id"] = ids[dst]
        edges.append(Edge(ids[src], ids[dst], kind, evidence))
    section_by_key = {section.key: section for section in sections}
    spans: dict[str, list[int]] = {}
    atoms = []
    for order, node in enumerate(drafts):
        evidence = {"rule": "heading_stack"}
        if "outline_page" in node.attrs:
            evidence["outline_page"] = node.attrs["outline_page"]
        edges.append(Edge(ids[node], node.section_key, "belongs_to", evidence))
        edges.extend(
            Edge(ids[node], ids[node], kind, evidence) for kind, evidence in _continuity(node)
        )
        section = section_by_key[node.section_key]
        while section is not None:
            spans.setdefault(section.key, [order, order + 1])[1] = order + 1
            section = section_by_key.get(section.parent_key)
        units = node.units or (
            _sentence_units(node.text) if node.kind in ("prose", "listitem") else ()
        )
        atoms.append(
            Atom(
                ids[node],
                node.kind,
                node.text,
                node.sources,
                units,
                node.repeat_context,
                node.section_key,
                node.title_path,
                order,
                node.attrs,
                tuple(node.flags),
            )
        )
    sections = [
        replace(section, start_order=spans[section.key][0], end_order=spans[section.key][1])
        if section.key in spans
        else section
        for section in sections
    ]
    return DocumentGraph(tuple(atoms), tuple(sections), tuple(edges))
