"""Budgeted retrieval slices and section-local parent views for PDF document graphs."""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING

from backend.app.services.chunker import ChildChunk, ParentChunk
from backend.app.services.structured_chunker import _MAX_CHILD_BYTES, _anchor, _Budget, _join

if TYPE_CHECKING:
    from backend.app.services.pdf_document_model import Atom, DocumentGraph

CHUNK_RULE_VERSION = "structured-v2"
_PARENT_BUDGET = 1200
_MAX_CONTEXT_CHARS = 256
_SPAN = tuple[int, int]
_SENTENCE_END = re.compile(
    r"[。！？；!?;]+|\.(?=\s|$)|[:：](?=[ \t]*(?:\r?\n|\([0-9]+\)|（[0-9]+）))|\r\n|[\r\n]"
)
_QUOTES = dict(zip("（([{“‘「『【《", "）)]}”’」』】》", strict=True))
_CODE_TOKEN = re.compile(
    r'/\*[\s\S]*?(?:\*/|\Z)|//[^\r\n]*|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|[{};]'
)
_CODE_CONDITIONAL = re.compile(r"^\s*#\s*(if(?:def|ndef)?|endif)\b")
_SIGNATURE = re.compile(r"^\s*(?:[\w*]+\s+)+[\w*]+\s*\(")


@dataclass(frozen=True)
class _Unit:
    start: int
    end: int
    group: str = ""
    starts_group: bool = False
    row: dict | None = None


def _sentence_units(text: str) -> Iterator[_Unit]:
    stack = []
    cursor = start = 0
    for boundary in _SENTENCE_END.finditer(text):
        for char in text[cursor : boundary.start()]:
            if stack and char == stack[-1]:
                stack.pop()
            elif char in _QUOTES:
                stack.append(_QUOTES[char])
            elif char == '"':
                stack.append(char)
        # Punctuation just before a closing quote is not an internal break.
        end = boundary.end()
        while stack and end < len(text) and text[end] == stack[-1]:
            stack.pop()
            end += 1
        cursor = end
        if not stack:
            yield _Unit(start, end)
            start = end
    if start < len(text):
        yield _Unit(start, len(text))


def _line_units(text: str, start: int = 0, end: int | None = None) -> Iterator[_Unit]:
    for line in text[start:end].splitlines(keepends=True):
        stop = start + len(line)
        yield _Unit(start, stop)
        start = stop


def _code_units(text: str) -> Iterator[_Unit]:
    """C-like top-level units; quotes/comments are excluded from brace counting."""
    tokens = iter(_CODE_TOKEN.finditer(text))
    token = next(tokens, None)
    start = braces = conditional = 0
    for line in _line_units(text):
        last = None
        while token is not None and token.start() < line.end:
            if token.end() > line.end:
                break  # An open comment/string spans the current line.
            last = token.group()
            braces = max(0, braces + (last == "{") - (last == "}"))
            token = next(tokens, None)
        else:
            line_text = text[line.start : line.end].lstrip()
            directive = _CODE_CONDITIONAL.match(line_text)
            if directive and not braces:
                conditional = max(0, conditional + (1 if directive[1] != "endif" else -1))
            if (
                not braces
                and not conditional
                and (
                    last in {";", "}"}
                    or (last and last.startswith("/*"))
                    or (line_text.startswith("#") and not line_text.rstrip().endswith("\\"))
                )
            ):
                yield _Unit(start, line.end)
                start = line.end
    if start < len(text):
        yield _Unit(start, len(text))


def _row_records(atom: Atom) -> Iterator[dict]:
    rows = atom.attrs.get("rows", ())
    continuity = atom.attrs.get("continuity") or {}
    header = atom.attrs.get("header")
    page = None
    for row in rows:
        next_page = row.get("page")
        repeated = (
            page is not None
            and page != next_page
            and header
            and row.get("cells") == header
            and continuity.get("header_repeated_on_continuation")
        )
        page = next_page
        if not repeated and " | ".join(row.get("cells", ())):
            yield row


def _units(atom: Atom) -> Iterator[_Unit]:
    text = atom.text
    if atom.units:
        units = atom.units
        last = 0
        for start, end in units:
            if not last <= start < end <= len(text):
                raise ValueError(f"{atom.atom_id!r}: invalid unit offsets")
            last = end
        rows = iter(_row_records(atom)) if atom.kind == "table" else iter(())
        start = 0
        group = ""
        for i, (unit_start, unit_end) in enumerate(units):
            end = units[i + 1][0] if i + 1 < len(units) else len(text)
            row = next(rows, None)
            # Do not infer a row association when the units and artifact disagree.
            if row is not None and " | ".join(row.get("cells", ())) != text[unit_start:unit_end]:
                rows = iter(())
                row = None
            is_group = row is not None and row.get("role") == "group"
            if is_group:
                group = text[unit_start:unit_end]
            yield _Unit(start, end, group, is_group, row)
            start = end
    elif atom.kind == "table":
        yield from _line_units(text)
    elif atom.kind == "code":
        yield from _code_units(text)
    elif atom.kind in {"figure", "image"}:
        if text:
            yield _Unit(0, len(text))
    else:
        yield from _sentence_units(text)


def _prefix_end(start: int, end: int, fits: Callable[[int], bool]) -> int:
    """Geometric probes + refinement. Only return a positively checked prefix."""
    low = start
    step = 1
    while low < end:
        high = min(start + step, end)
        if not fits(high):
            high -= 1
            while high > low:
                mid = (low + high + 1) // 2
                if fits(mid):
                    low = mid
                else:
                    high = mid - 1
            break
        low = high
        step *= 2
    return low


def _text_attr(atom: Atom, name: str) -> str:
    value = atom.attrs.get(name)
    return value if isinstance(value, str) else ""


def _location(source, start: int | None, end: int | None) -> dict:
    return {
        "page": source.page,
        "bbox": list(source.bbox) if source.bbox is not None else None,
        "start": start,
        "end": end,
    }


def _child_locations(atom: Atom, start: int, end: int) -> list[dict]:
    result = []
    whole = start == 0 and end == len(atom.text)
    for source in atom.sources:
        if whole:
            result.append(_location(source, source.start, source.end))
        elif source.start is not None and source.end is not None:
            low, high = max(start, source.start), min(end, source.end)
            if low < high:
                result.append(_location(source, low, high))
        elif atom.kind in {"figure", "image"}:
            # The raster locator applies to all text views of the same image.
            result.append(_location(source, None, None))
    return result


def _source_fields(locations: list[dict]) -> tuple[int | None, tuple | None]:
    if not locations:
        return None, None
    first = locations[0]
    return first["page"], tuple(first["bbox"]) if len(locations) == 1 and first["bbox"] else None


def _pages(locations: list[dict]) -> list[int]:
    return sorted({location["page"] for location in locations})


def _contexts(*items: str, content: str = "") -> list[str]:
    present = set()
    result = []
    for item in items:
        item = item.strip()
        if item and item not in present and not content.lstrip().startswith(item):
            result.append(item)
            present.add(item)
    return result


def _optional_view(content: str, contexts: list[str], budget: _Budget) -> str:
    prefix = ""
    for context in contexts:
        if len(context) <= _MAX_CONTEXT_CHARS:
            trial = _join(prefix, context)
            if budget.within(_join(trial, content)):
                prefix = trial
    return _join(prefix, content)


def _table_header(atom: Atom, start: int, budget: _Budget) -> tuple[str, bool]:
    header = atom.repeat_context.strip()
    if not header or (start == 0 and atom.text.startswith(header)):
        return "", False
    # Reserve enough room for a usable piece of data, not just a label. Canonical
    # header text remains indexed in its own source range even when abbreviated.
    probe = atom.text[start : start + max(1, min(16, budget.limit // 4))]
    if len(header) <= _MAX_CONTEXT_CHARS and budget.within(_join(header, probe)):
        return header, False
    columns = len(atom.attrs.get("header") or header.split(" | "))
    head = ""
    for column in range(1, columns + 1):
        trial = f"{head}|{column}" if head else str(column)
        if not budget.within(_join(trial, probe)):
            break
        head = trial
    return head, True


def _row_geometry(unit: _Unit, atom: Atom) -> dict | None:
    if unit.row is None:
        return None
    row = unit.row
    page = row.get("page")
    cells = row.get("cell_sources") or ()
    cell_boxes = [
        dict(cell, bbox=list(cell["bbox"]))
        for cell in cells
        if isinstance(cell, dict) and cell.get("bbox") is not None
    ]
    bbox = row.get("bbox")
    if bbox is None and not cell_boxes and "y0" in row and "y1" in row:
        # Artifact supplies the row's y band and its table part's x extent.
        source = next((loc for loc in atom.sources if loc.page == page and loc.bbox), None)
        if source is not None:
            bbox = [source.bbox[0], row["y0"], source.bbox[2], row["y1"]]
    return {
        "page": page,
        "row": row.get("row"),
        "bbox": list(bbox) if bbox else None,
        "cell_sources": cell_boxes,
    }


def _code_context(atom: Atom, line_range: tuple[int, int], signature: str) -> str:
    start_line, end_line = line_range
    label = _text_attr(atom, "filename") or signature or f"代码块#{atom.order + 1}"
    language = _text_attr(atom, "language")
    if not language and (label.endswith((".c", ".h")) or "#include" in atom.text):
        language = "C"
    return "｜".join(
        _contexts(
            language, _text_attr(atom, "lead_in")[:32], label[:72], f"[L{start_line}-L{end_line}]"
        )
    )


def _slices(
    atom: Atom, budget: _Budget, units: list[_Unit]
) -> Iterator[tuple[_SPAN, str, list[_Unit], str, list[str]]]:
    text = atom.text
    kind = atom.kind
    # At the normal budget, leave room for useful lead-in/signature context
    # before packing oversized code. Tiny diagnostic budgets prioritize text.
    reserve = 0
    if kind == "code" and budget.limit >= 128:
        sample = _code_context(atom, (1, 999), "") + "\n"
        reserve = min(budget.limit // 3, budget.count(sample))
    packing_budget = _Budget(budget.limit - reserve, budget.count_tokens)
    if kind in {"figure", "image"}:
        strategy = "figure"
    elif kind == "table":
        strategy = "table_rows"
    elif kind == "code":
        strategy = "code_units"
    else:
        strategy = "text_sentences"
    if (
        text
        and packing_budget.within(text)
        and not any(unit.starts_group and unit.start for unit in units)
    ):
        whole = {"table": "table_whole", "code": "code_whole"}.get(kind)
        yield (
            (0, len(text)),
            whole or ("text_paragraph" if strategy == "text_sentences" else strategy),
            units,
            text,
            [],
        )
        return

    def fits(start: int, end: int, prefix: str = "", *, hard_only: bool = False) -> bool:
        active_budget = budget if hard_only else packing_budget
        return end - start <= _MAX_CHILD_BYTES and active_budget.within(
            _join(prefix, text[start:end])
        )

    def fragments(
        unit: _Unit, label: str
    ) -> Iterator[tuple[_SPAN, str, list[_Unit], str, list[str]]]:
        start = unit.start
        while start < unit.end:
            prefix, abbreviated = (
                _table_header(atom, start, budget) if kind == "table" else ("", False)
            )
            if prefix and not fits(start, start + 1, prefix):
                prefix = ""
                abbreviated = True
            end = _prefix_end(start, unit.end, lambda stop, s=start, p=prefix: fits(s, stop, p))
            if end == start and reserve:
                end = _prefix_end(
                    start, unit.end, lambda stop, s=start: fits(s, stop, hard_only=True)
                )
            if end == start:
                raise ValueError(
                    f"{atom.atom_id!r}: child_budget cannot fit text at offset {start}"
                )
            flags = ["fragmented"]
            if kind == "table":
                flags.append("wide_row")
            if abbreviated:
                flags.append("header_abbrev" if prefix else "header_omitted")
            yield (start, end), label, [unit], _join(prefix, text[start:end]), flags
            start = end

    start = end = 0
    prefix = ""
    flags = []
    packed = []
    for unit in units:
        if packed and not unit.starts_group and fits(start, unit.end, prefix):
            end = unit.end
            packed.append(unit)
            continue
        if packed:
            yield (start, end), strategy, packed, _join(prefix, text[start:end]), flags
            packed = []
        start, end = unit.start, unit.end
        prefix, abbreviated = _table_header(atom, start, budget) if kind == "table" else ("", False)
        flags = ["header_abbrev" if prefix else "header_omitted"] if abbreviated else []
        if fits(start, end, prefix):
            packed = [unit]
        elif kind == "code":
            lines = list(_line_units(text, start, end))
            line_start = line_end = start
            for line in lines:
                if line_end > line_start and not fits(line_start, line.end):
                    yield (line_start, line_end), "code_lines", [], text[line_start:line_end], []
                    line_start = line_end
                if fits(line_start, line.end):
                    line_end = line.end
                else:
                    yield from fragments(line, "code_fragment")
                    line_start = line_end = line.end
            if line_end > line_start:
                yield (line_start, line_end), "code_lines", [], text[line_start:line_end], []
        else:
            yield from fragments(
                unit,
                {
                    "table": "table_row_fragment",
                    "figure": "figure_fragment",
                    "image": "figure_fragment",
                }.get(kind, "text_fragment"),
            )
    if packed:
        yield (start, end), strategy, packed, _join(prefix, text[start:end]), flags


def _children(
    atom: Atom, seq: int, parent_seq: int, budget: _Budget, relations: list[dict], back_refs: str
) -> Iterator[ChildChunk]:
    units = list(_units(atom))
    locations = _child_locations(atom, 0, len(atom.text))
    title = " › ".join(atom.title_path)
    caption = _text_attr(atom, "caption")
    lead_in = _text_attr(atom, "lead_in")
    line_starts = [0]
    signature_starts = []
    signatures = []
    if atom.kind == "code":
        for line in _line_units(atom.text):
            if line.start:
                line_starts.append(line.start)
            payload = atom.text[line.start : line.end].strip()
            if _SIGNATURE.match(payload) and not payload.endswith(";"):
                signature_starts.append(line.start)
                signatures.append(payload)
    for span, strategy, packed, payload, flags in _slices(atom, budget, units):
        start, end = span
        sources = _child_locations(atom, start, end)
        page, bbox = _source_fields(sources)
        metadata = {
            "rule_version": CHUNK_RULE_VERSION,
            "atom_id": atom.atom_id,
            "section_key": atom.section_key,
            "doc_order": atom.order,
            "title_path": list(atom.title_path),
            "strategy": strategy,
            "char_span": [start, end],
            "source_locations": sources,
            "relations": relations,
            "flags": list(dict.fromkeys([*atom.flags, *flags])),
            "pages": _pages(sources),
            "parent_pages": _pages(locations),
            "token_count_mode": budget.mode,
        }
        if "group_id" in atom.attrs:
            metadata["group_id"] = atom.attrs["group_id"]
        if atom.kind == "code":
            line_range = (bisect_right(line_starts, start), bisect_left(line_starts, end))
            metadata["line_range"] = list(line_range)
            signature_idx = bisect_right(signature_starts, start) - 1
            signature = signatures[signature_idx] if signature_idx >= 0 else ""
            full_context = _code_context(atom, line_range, signature)
            if budget.within(_join(full_context, payload)):
                contexts = _contexts(full_context, title, content=payload)
            else:
                contexts = _contexts(
                    _code_context(atom, line_range, ""),
                    lead_in[:32],
                    f"[L{line_range[0]}-L{line_range[1]}]",
                    title,
                    content=payload,
                )
                if contexts and budget.within(_join(contexts[0], payload)):
                    contexts = _contexts(contexts[0], title, content=payload)
        elif atom.kind == "table":
            group = packed[0].group if packed else ""
            contexts = _contexts(caption, group, title, content=payload)
            metadata["row_bboxes"] = [
                geometry for unit in packed if (geometry := _row_geometry(unit, atom))
            ]
        elif atom.kind in {"figure", "image"}:
            contexts = _contexts(caption, lead_in, title, content=payload)
        else:
            contexts = _contexts(back_refs, title, content=payload)
        # Preserve every canonical span. Context assists matching but never modifies citations.
        content = _optional_view(payload, contexts, budget)
        yield ChildChunk(
            seq,
            parent_seq,
            content,
            budget.count(content),
            "figure" if atom.kind == "image" else "prose" if atom.kind == "caption" else atom.kind,
            page,
            bbox,
            _anchor(atom.atom_id),
            metadata,
        )
        seq += 1


def _description_child(
    atom: Atom, description: str, seq: int, parent_seq: int, budget: _Budget,
    relations: list[dict],
) -> ChildChunk:
    """One extra searchable natural-language child per enriched atom (方案A).

    The AI description is an independent retrieval surface that cites the same
    source locations as the atom it summarizes; the source atom's own children
    remain untouched so citations keep their char_span/line/page provenance.
    """
    locations = _child_locations(atom, 0, len(atom.text))
    page, bbox = _source_fields(locations)
    title = " › ".join(atom.title_path)
    caption = _text_attr(atom, "caption")
    lead_in = _text_attr(atom, "lead_in")
    contexts = _contexts(title, caption, lead_in, content=description)
    content = _optional_view(description, contexts, budget)
    metadata = {
        "rule_version": CHUNK_RULE_VERSION,
        "atom_id": atom.atom_id,
        "section_key": atom.section_key,
        "doc_order": atom.order,
        "title_path": list(atom.title_path),
        "strategy": "ai_description",
        "description_kind": atom.kind,
        "char_span": [0, len(atom.text)],
        "source_locations": locations,
        "relations": relations,
        "flags": list(dict.fromkeys([*atom.flags, "ai_description"])),
        "pages": _pages(locations),
        "parent_pages": _pages(locations),
        "token_count_mode": budget.mode,
    }
    return ChildChunk(
        seq,
        parent_seq,
        content,
        budget.count(content),
        atom.kind,
        page,
        bbox,
        _anchor(atom.atom_id),
        metadata,
    )


def _parent_view(atom: Atom) -> tuple[str, int]:
    prefix = ""
    if atom.kind in {"table", "figure", "image", "code"}:
        caption, lead = _text_attr(atom, "caption"), _text_attr(atom, "lead_in")
        prefix = "\n".join(_contexts(lead, caption, content=atom.text))
    content = _join(prefix, atom.text)
    return content, len(content) - len(atom.text)


def _windows(
    atoms: list[Atom], budget: _Budget, overlap: int
) -> Iterator[tuple[list[tuple[Atom, str, int]], int]]:
    window = []
    size = 0
    borrowed = 0
    for atom in atoms:
        view, offset = _parent_view(atom)
        cost = budget.count(view)
        entry = atom, view, offset
        if window and (
            atom.section_key != window[-1][0].section_key or size + 2 + cost > _PARENT_BUDGET
        ):
            yield window, borrowed
            tail = window[-1]
            tail_cost = budget.count(tail[1])
            if (
                overlap
                and atom.section_key == tail[0].section_key
                and tail_cost + 2 + cost <= _PARENT_BUDGET
            ):
                window, size, borrowed = [tail], tail_cost, 1
            else:
                window, size, borrowed = [], 0, 0
        size += (2 if window else 0) + cost
        window.append(entry)
    if window:
        yield window, borrowed


def chunk_document_graph(
    graph: DocumentGraph,
    *,
    child_budget: int = 512,
    overlap: int = 0,
    count_tokens: Callable[[str], int] | None = None,
    enrichment: dict[str, str] | None = None,
) -> list[ParentChunk]:
    """Render graph atoms as bounded children and section-local parent contexts.

    The default budget estimates tokens by UTF-8 encoded byte length. An injected
    counter measures the entire child view, including its contextual prefix. No
    child exceeds 65,535 UTF-8 bytes. An indivisible code point that cannot fit
    raises ValueError rather than silently dropping source text. Each parent owns
    children for its primary atoms only; overlap is zero or one whole prior atom,
    when it can fit next to the next atom within the 1200-unit parent target.

    ``enrichment`` optionally maps atom_id -> AI description text (方案A). Each
    matching primary atom emits one extra ``ai_description`` child in addition to
    its canonical children; atom_ids with no entry are unchanged.
    """
    if child_budget <= 0 or overlap not in (0, 1):
        raise ValueError("child_budget must be positive and overlap must be 0 or 1")
    budget = _Budget(child_budget, count_tokens)
    descriptions = enrichment or {}
    by_id = {atom.atom_id: atom for atom in graph.atoms}
    bound_captions = set()
    relations = defaultdict(list)
    references = defaultdict(list)
    for edge in graph.edges:
        record = {
            "source_id": edge.source_id,
            "target_id": edge.target_id,
            "kind": edge.kind,
            "evidence": dict(edge.evidence),
        }
        relations[edge.source_id].append(record)
        if edge.target_id != edge.source_id:
            relations[edge.target_id].append(record)
        if edge.kind == "caption_of":
            bound_captions.add(edge.source_id)
        if (
            edge.kind in {"back_ref_to", "number_ref_to"}
            and (target := by_id.get(edge.target_id)) is not None
        ):
            label = _text_attr(target, "caption") or _text_attr(target, "number")
            if label and label not in references[edge.source_id]:
                references[edge.source_id].append(label)

    atoms = sorted(
        (
            atom
            for atom in graph.atoms
            if atom.text
            and atom.kind not in {"toc", "decor", "heading"}
            and atom.attrs.get("role") != "heading"
            and not (
                atom.kind == "caption"
                and (atom.atom_id in bound_captions or atom.attrs.get("bound"))
            )
        ),
        key=lambda atom: atom.order,
    )
    parents = []
    child_seq = 0
    for parent_seq, (window, borrowed) in enumerate(_windows(atoms, budget, overlap)):
        children = []
        atom_views = []
        parent_locations = []
        offset = 0
        for i, (atom, view, prefix_len) in enumerate(window):
            view_end = offset + len(view)
            atom_views.append(
                {
                    "atom_id": atom.atom_id,
                    "char_span": [offset, view_end],
                    "doc_order": atom.order,
                    "kind": atom.kind,
                    "attrs": dict(atom.attrs),
                    "flags": list(atom.flags),
                }
            )
            for source in atom.sources:
                start = offset + prefix_len + source.start if source.start is not None else None
                end = offset + prefix_len + source.end if source.end is not None else None
                parent_locations.append(dict(_location(source, start, end), atom_id=atom.atom_id))
            if i >= borrowed:
                new_children = list(
                    _children(
                        atom,
                        child_seq,
                        parent_seq,
                        budget,
                        relations[atom.atom_id],
                        "｜".join(references[atom.atom_id]),
                    )
                )
                child_seq += len(new_children)
                description = descriptions.get(atom.atom_id)
                if description and description.strip():
                    new_children.append(
                        _description_child(
                            atom, description, child_seq, parent_seq, budget,
                            relations[atom.atom_id],
                        )
                    )
                    child_seq += 1
                children.extend(new_children)
            offset = view_end + 2
        content = "\n\n".join(view for _, view, _ in window)
        first = window[0][0]
        page, bbox = _source_fields(parent_locations)
        atom_ids = [atom.atom_id for atom, _, _ in window]
        metadata = {
            "rule_version": CHUNK_RULE_VERSION,
            "atom_ids": atom_ids,
            "section_key": first.section_key,
            "doc_order": first.order,
            "title_path": list(first.title_path),
            "strategy": "section_window",
            "pages": _pages(parent_locations),
            "source_locations": parent_locations,
            "primary_atom_ids": atom_ids[borrowed:],
            "overlap_atom_ids": atom_ids[:borrowed],
            "atom_views": atom_views,
            "flags": ["overlap_atom"] if borrowed else [],
            "token_count_mode": budget.mode,
        }
        parents.append(
            ParentChunk(
                parent_seq,
                content,
                budget.count(content),
                tuple(children),
                children[0].block_type if len(window) == 1 else None,
                page,
                bbox,
                _anchor(first.atom_id) if len(window) == 1 else None,
                metadata,
            )
        )
    return parents
