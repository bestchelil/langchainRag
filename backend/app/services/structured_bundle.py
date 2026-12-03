"""Read the LVGL analysis artifact format without opening the original PDF.

The bundle is an explicitly selected local input. Its JSON is still validated:
redundant evidence is used to cross-check artifacts, not to repair them silently.
"""
from __future__ import annotations

import json
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import Any

from .structured_chunker import Locator, StructuredBlock

_Box = tuple[float, float, float, float]
_TOL = 1.1  # Same PDF, but exporters round coordinates differently.


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _object(value: Any, where: str) -> dict:
    _require(isinstance(value, dict), f"{where}: expected object")
    return value


def _array(value: Any, where: str) -> list:
    _require(isinstance(value, list), f"{where}: expected array")
    return value


def _string(value: Any, where: str) -> str:
    _require(isinstance(value, str) and bool(value.strip()), f"{where}: expected text")
    return value


def _integer(value: Any, lower: int, where: str) -> int:
    _require(type(value) is int and value >= lower, f"{where}: invalid integer")
    return value


def _number(value: Any, where: str) -> float:
    _require(type(value) in (int, float) and math.isfinite(value), f"{where}: invalid coordinate")
    return float(value)


def _box(value: Any, where: str, *, cross_page_code: bool = False) -> _Box:
    coords = _array(value, where)
    _require(len(coords) == 4, f"{where}: expected four bbox coordinates")
    x0, y0, x1, y1 = (_number(coord, where) for coord in coords)
    _require(x0 < x1 and (cross_page_code or y0 <= y1), f"{where}: inverted bbox")
    return x0, y0, x1, y1


def _page(value: Any, page_count: int, where: str) -> int:
    page = _integer(value, 1, where)
    _require(page <= page_count, f"{where}: page outside document")
    return page


def _pages(value: Any, page_count: int, where: str, *, adjacent: bool = True) -> tuple[int, ...]:
    pages = tuple(_page(p, page_count, where) for p in _array(value, where))
    _require(bool(pages), f"{where}: no pages")
    if adjacent:
        _require(all(b == a + 1 for a, b in zip(pages, pages[1:])), f"{where}: non-consecutive pages")
    return pages


def _read(root: Path, filename: str) -> Any:
    try:
        return json.loads((root / filename).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"{filename}: {exc}") from exc


def _near(a: _Box, b: _Box) -> bool:
    return all(abs(x - y) <= _TOL for x, y in zip(a, b))


def _fold_space(value: str) -> str:
    return "".join(value.split())


def _below(caption: _Box, target: _Box, *, max_gap: float) -> bool:
    center = (caption[0] + caption[2]) / 2
    return target[0] <= center <= target[2] and -_TOL <= caption[1] - target[3] <= max_gap


@dataclass
class _Entry:
    page: int
    bbox: _Box
    block: StructuredBlock
    level: int | None = None


def _located(key: str, kind: str, text: str, page: int, bbox: _Box, **metadata: Any) -> _Entry:
    return _Entry(page, bbox, StructuredBlock(key, kind, text, (), (Locator(page, bbox, 0, len(text)),), metadata))


def _balances(text: str) -> dict[str, int]:
    # Mirror extract.py's diagnostic (not a C parser, nor a validity check).
    raw = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    raw = re.sub(r"//[^\n]*", "", raw)
    raw = re.sub(r'"[^"\n]*"', '""', raw)
    return {name: raw.count(left) - raw.count(right) for name, (left, right) in
            zip(("curly", "paren", "square"), ("{}", "()", "[]"))}


def _code_chains(payload: Any, page_count: int) -> dict[tuple[tuple[int, ...], float], dict]:
    chains: dict[tuple[tuple[int, ...], float], dict] = {}
    for obj in _array(payload, "code_continuity.json"):
        chain = _object(obj, "code_continuity.json")
        where = f"code continuity {chain.get('block_id')!r}"
        _string(chain.get("block_id"), where)
        pages = _pages(chain.get("pages"), page_count, where)
        parts = [_object(part, where) for part in _array(chain.get("parts"), where)]
        _require(len(pages) > 1 and len(pages) == len(parts) == _integer(chain.get("n_parts"), 2, where),
                 f"{where}: part count disagrees with page list")
        _require(tuple(_page(part.get("page"), page_count, where) for part in parts) == pages,
                 f"{where}: part pages disagree")
        match = (pages, _number(parts[0].get("band_y0"), where))
        _require(match not in chains, f"{where}: duplicate chain")
        chains[match] = chain
    return chains


def _code_entry(key: str, obj: dict, page: int, bbox: _Box, page_count: int,
                chains: dict[tuple[tuple[int, ...], float], dict]) -> _Entry:
    where = f"code {key} (page {page})"
    text = _string(obj.get("text"), where)
    pages = _pages(obj.get("pages"), page_count, where)
    split = len(pages) > 1
    _require(pages[0] == page and obj.get("split_across_pages") is split, f"{where}: invalid split metadata")
    if not split:
        return _located(key, "code", text, page, bbox, shape=obj.get("shape"))
    chain = chains.pop((pages, bbox[1]), None)
    _require(chain is not None, f"{where}: missing matching code continuity")
    lines = text.split("\n")
    nonblank = sum(bool(line) for line in lines)
    _require(chain.get("text") == text and _integer(chain.get("n_lines"), 1, where) == nonblank
             and obj.get("n_lines", nonblank) == nonblank and obj.get("n_rows", len(lines)) == len(lines),
             f"{where}: stale code continuity (text or line count)")
    for record, field in ((obj, "balance"), (chain, "balance_merged")):
        if field in record:
            _require(record[field] == _balances(text), f"{where}: stale code continuity ({field})")
    sources = []
    line_index = offset = 0
    for part in chain["parts"]:
        count = _integer(part.get("n_lines"), 1, where)
        start = line_index
        for _ in range(count):
            while line_index < len(lines) and not lines[line_index]:
                line_index += 1
            _require(line_index < len(lines), f"{where}: cannot resolve code continuity part boundaries")
            line_index += 1
        # Each extracted part starts and ends with actual text; only interior blank
        # lines are retained. Boundary hints are prefixes truncated to 100 chars.
        piece_lines = lines[start:line_index]
        piece = "\n".join(piece_lines)
        _require(piece_lines[0] and part.get("first_line") == piece_lines[0][:100]
                 and part.get("last_line") == piece_lines[-1][:100],
                 f"{where}: stale code continuity (part boundaries)")
        if "band_rows" in part:
            _require(_integer(part["band_rows"], 1, where) >= len(piece_lines),
                     f"{where}: part has more lines than its band")
        if "last_char" in part:
            _require(part["last_char"] == piece.rstrip()[-1:], f"{where}: stale code continuity (last_char)")
        if "balance" in part:
            _require(part["balance"] == _balances(piece), f"{where}: stale code continuity (part balance)")
        top, bottom = (_number(part.get(field), where) for field in ("band_y0", "band_y1"))
        _require(top < bottom, f"{where}: invalid code continuity band")
        end = offset + len(piece)
        # x bounds are supplied by elements, y bounds by this page's continuity part.
        sources.append(Locator(part["page"], (bbox[0], top, bbox[2], bottom), offset, end))
        offset = end + 1
    _require(line_index == len(lines) and sources[-1].bbox[3] == bbox[3],
             f"{where}: code continuity does not cover element")
    return _Entry(page, sources[0].bbox, StructuredBlock(
        key, "code", text, (), tuple(sources), {"shape": obj.get("shape"), "continuity_id": chain["block_id"]},
    ))


def _image_path(root: Path, value: Any) -> str:
    name = _string(value, "image file")
    path = PurePosixPath(name)
    # Reject drive/UNC/backslash paths, Windows ADS, dot segments and escape-by-symlink.
    _require(len(path.parts) >= 2 and path.parts[0] == "images" and
             re.fullmatch(r"images/(?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+", name) is not None and
             all(part not in (".", "..") and not part.endswith(".") and
                 not re.fullmatch(r"(?i:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?", part)
                 for part in name.split("/")), f"unsafe image file reference: {name!r}")
    target = root.joinpath(*path.parts).resolve()
    _require(target.is_relative_to(root / "images") and target.is_file(),
             f"image file missing or outside bundle's images directory: {name!r}")
    return path.as_posix()


def _images(root: Path, payload: Any, page_count: int) -> dict[str, tuple[dict, list[tuple[int, _Box]]]]:
    manifest = {}
    for entry in _array(payload, "images.json"):
        row = _object(entry, "images.json")
        name = _image_path(root, row.get("file"))
        pages = _pages(row.get("pages"), page_count, name, adjacent=False)
        boxes = [_box(b, name) for b in _array(row.get("bboxes"), name)]
        _require(name not in manifest and len(pages) == len(boxes), f"{name}: invalid or duplicate image manifest entry")
        manifest[name] = (row, list(zip(pages, boxes)))
    return manifest


def _image_entry(key: str, obj: dict, page: int, bbox: _Box,
                 manifest: dict[str, tuple[dict, list[tuple[int, _Box]]]]) -> _Entry:
    file = obj.get("file")
    metadata: dict[str, Any] = {}
    if file is not None:
        key_file = _string(file, "image element file")
        match = manifest.get(key_file)
        _require(match is not None and any(p == page and _near(b, bbox) for p, b in match[1]),
                 f"image {key}: missing manifest placement for {file!r}")
        metadata = {k: match[0][k] for k in ("file", "xref", "width", "height", "digest") if k in match[0]}
    else:
        # Preserve the source element without guessing an asset or OCR data.
        metadata["file"] = None
    return _Entry(page, bbox, StructuredBlock(key, "image", "[Image]", (), (Locator(page, bbox),), metadata))


def _table_entry(table: dict, page_count: int) -> _Entry:
    table_id = _string(table.get("id"), "normalized table id")
    where = f"normalized table {table_id}"
    pages = _pages(table.get("pages"), page_count, where)
    cont = _object(table.get("continuity"), where)
    cross = len(pages) > 1
    _require(cont.get("continuity") == ("merged" if cross else "ok")
             and cont.get("cross_page") is cross and _pages(cont.get("pages"), page_count, where) == pages,
             f"{where}: unresolved or inconsistent table continuity")
    repeated = cont.get("header_repeated_on_continuation")
    if cross:
        _require(cont.get("row_cut") is False and type(repeated) is bool,
                 f"{where}: unresolved row boundary or continuation header")

    parts = [_object(part, where) for part in _array(table.get("bbox_per_page"), where)]
    _require(tuple(_page(part.get("page"), page_count, where) for part in parts) == pages,
             f"{where}: geometry pages disagree")
    boxes = {part["page"]: _box(part.get("bbox"), where) for part in parts}
    columns = _integer(table.get("n_cols"), 1, where)
    header = _array(table.get("header"), where)
    rows = [_object(row, where) for row in _array(table.get("rows"), where)]
    _require(rows and _integer(table.get("n_rows_total"), 1, where) == len(rows), f"{where}: invalid row count")
    _require(not header or header == rows[0].get("cells"), f"{where}: header does not match the first row")
    _require(not (cross and repeated and not header), f"{where}: cannot resolve a repeat without a header")
    if table.get("caption") is not None:
        _string(table["caption"], where)
    if "caption_source" in table:
        source = _object(table["caption_source"], where)
        _require(_page(source.get("page"), page_count, where) in pages, f"{where}: caption on unrelated page")
        _box(source.get("bbox"), where)

    text_rows = []
    units = []
    row_spans: dict[int, list[tuple[int, int]]] = defaultdict(list)
    by_page: dict[int, list[dict]] = defaultdict(list)
    previous_y1: dict[int, float] = {}
    offset = 0
    repeat_context = ""
    for index, row in enumerate(rows):
        page = _page(row.get("page"), page_count, where)
        _require(page in boxes and (index == 0 or page >= rows[index - 1]["page"]),
                 f"{where}: rows are not in page order")
        _integer(row.get("row"), 0, where)
        cells = _array(row.get("cells"), where)
        spans = _array(row.get("col_spans"), where)
        _require(all(isinstance(cell, str) for cell in cells) and len(cells) == len(spans)
                 and sum(_integer(span, 1, where) for span in spans) == columns,
                 f"{where}: invalid cells or column spans")
        top, bottom = (_number(row.get(field), where) for field in ("y0", "y1"))
        _require(boxes[page][1] - _TOL <= top < bottom <= boxes[page][3] + _TOL
                 and top >= previous_y1.get(page, top) - _TOL, f"{where}: row outside its part or out of order")
        previous_y1[page] = bottom
        continuation_first = page != pages[0] and not by_page[page]
        by_page[page].append(row)
        if continuation_first and header:
            _require((cells == header) is repeated, f"{where}: stale repeated-header evidence")
            if repeated:
                # Preserve the physical row in metadata, but not in canonical text.
                continue
        # The delimiter only separates physical cells. A spanning group has one
        # cell, not the same heading duplicated under each logical column.
        line = " | ".join(cells)
        if index == 0 and header and any(cell.strip() for cell in header):
            repeat_context = line
        if not line:  # Preserve entirely empty single-cell rows in metadata.
            continue
        end = offset + len(line)
        text_rows.append(line)
        units.append((offset, end))
        row_spans[page].append((offset, end))
        offset = end + 1

    _require(text_rows and all(by_page[p] for p in pages), f"{where}: missing rows")
    for part in parts:
        _require(_integer(part.get("n_rows"), 1, where) == len(by_page[part["page"]]),
                 f"{where}: stale part row count")
    if cross:
        # The exporter records one seam with explicit adjacent row identifiers.
        # Do not infer unrecorded junctions or accept not-yet-merged exports.
        junction = _object(cont.get("junction"), where)
        _require(len(pages) == 2 and junction.get("from_page") == pages[0] and junction.get("to_page") == pages[1]
                 and junction.get("after_row") == by_page[pages[0]][-1]["row"]
                 and junction.get("before_row") == by_page[pages[1]][0]["row"],
                 f"{where}: stale or unresolved table junction")

    sources = tuple(Locator(p, boxes[p], row_spans[p][0][0], row_spans[p][-1][1])
                    if row_spans[p] else Locator(p, boxes[p]) for p in pages)
    metadata = {k: table[k] for k in ("id", "n_cols", "rows", "header", "continuity", "merged_cells") if k in table}
    return _Entry(pages[0], boxes[pages[0]], StructuredBlock(
        f"table:{table_id}", "table", "\n".join(text_rows), (), sources, metadata, tuple(units), repeat_context,
    ))


def _normalized_tables(payload: Any, page_count: int, element_pdf: Any,
                       regions: list[tuple[int, _Box]]) -> list[tuple[_Entry, dict]]:
    document = _object(payload, "tables.normalized.json")
    if "meta" in document:
        meta = _object(document["meta"], "tables.normalized.json meta")
        _require(meta.get("pages", page_count) == page_count and meta.get("pdf", element_pdf) == element_pdf,
                 "tables.normalized.json: PDF metadata does not match elements.json")
    tables = []
    keys = set()
    geometry: dict[int, list[_Box]] = defaultdict(list)
    seams: Counter[tuple[int, int]] = Counter()
    for raw in _array(document.get("tables"), "tables.normalized.json tables"):
        table = _object(raw, "normalized table")
        entry = _table_entry(table, page_count)
        _require(entry.block.key not in keys, f"duplicate normalized table: {entry.block.key}")
        keys.add(entry.block.key)
        for loc in entry.block.sources:
            _require(not any(_near(loc.bbox, b) for b in geometry[loc.page]),
                     f"{entry.block.key}: duplicate table geometry")
            geometry[loc.page].append(loc.bbox)
        pages = table["pages"]
        seams.update(zip(pages, pages[1:]))
        tables.append((entry, table))
    # Generic regions are corroboration only. Dropping an unmatched physical
    # region would silently lose content (e.g. the stale raw p26 T06 continuation).
    for page, box in regions:
        _require(sum(_near(box, candidate) for candidate in geometry[page]) == 1,
                 f"page {page}: unresolved table region {box}; verify tables.normalized.json")
    if "cross_page_pairs_checked" in document:
        reports: Counter[tuple[int, int]] = Counter()
        for raw in _array(document["cross_page_pairs_checked"], "table continuity reports"):
            report = _object(raw, "table continuity report")
            verdict = report.get("verdict")
            _require(verdict in ("merged", "independent"), f"unresolved table continuity verdict: {verdict!r}")
            seam = tuple(_page(report.get(k), page_count, "table continuity report") for k in ("from_page", "to_page"))
            if verdict == "merged":
                reports[seam] += 1
        _require(reports == seams, "stale table continuity reports: merged seams disagree with normalized tables")
    return tables


def _attach_captions(entries: list[_Entry], tables: list[tuple[_Entry, dict]]) -> list[_Entry]:
    captions = [entry for entry in entries if entry.block.kind == "caption"]
    candidates: dict[str, list[_Entry]] = defaultdict(list)
    requests: Counter[str] = Counter()
    targets = [(entry, None) for entry in entries if entry.block.kind == "image"] + tables
    for target, table in targets:
        key = target.block.key
        last = target.block.sources[-1]
        for cap in captions:
            if cap.page != last.page or not _below(cap.bbox, last.bbox, max_gap=12 if table else 15):
                continue
            if table:
                expected = table.get("caption")
                if not expected or _fold_space(expected) != _fold_space(cap.block.text):
                    continue
                proof = table.get("caption_source")
                if proof and (proof["page"] != cap.page or not _near(_box(proof["bbox"], key), cap.bbox)):
                    continue
            else:
                if not re.match(r"^(?:图\s*\d|fig(?:ure)?\.?\s*\d)", cap.block.text, re.IGNORECASE):
                    continue
                # The geometry only supports a local association. A distinct
                # prose/heading line in the gap defeats that evidence.
                if any(e.block.kind == "prose" and e.page == cap.page
                       and last.bbox[3] - _TOL <= e.bbox[1] < cap.bbox[1]
                       and min(e.bbox[2], last.bbox[2]) > max(e.bbox[0], last.bbox[0]) for e in entries):
                    continue
            candidates[key].append(cap)
            requests[cap.block.key] += 1
    attached = set()
    for target, table in targets:
        options = candidates[target.block.key]
        if len(options) != 1 or requests[options[0].block.key] != 1:
            continue
        cap = options[0]
        block = target.block
        metadata = {**block.metadata, "caption": cap.block.text}
        if table:
            # The rows remain first so their offsets are unchanged. A terminal
            # caption gets its own unit/locator, including on a continuation page.
            start = len(block.text) + 1
            end = start + len(cap.block.text)
            target.block = replace(block, text=f"{block.text}\n{cap.block.text}", metadata=metadata,
                                   units=(*block.units, (start, end)),
                                   sources=(*block.sources, Locator(cap.page, cap.bbox, start, end)))
        else:
            target.block = replace(block, text=cap.block.text, metadata=metadata,
                                   sources=(*block.sources, *cap.block.sources))
        attached.add(cap.block.key)
    return [entry for entry in entries if entry.block.key not in attached]


def load_structured_bundle(root: Path, *, preserve_captions: bool = False) -> list[StructuredBlock]:
    """Load a validated analysis bundle; opt in to unmerged graph inputs."""
    root = root.resolve()
    document = _object(_read(root, "elements.json"), "elements.json")
    page_count = _integer(document.get("page_count"), 1, "elements.json page_count")
    chains = _code_chains(_read(root, "code_continuity.json"), page_count)
    manifest = _images(root, _read(root, "images.json"), page_count)
    outline: dict[str, set[tuple[int, int]]] = defaultdict(set)
    if preserve_captions:
        for raw_heading in _array(document.get("toc", []), "elements.json toc"):
            heading = _object(raw_heading, "toc heading")
            title = _string(heading.get("title"), "toc title")
            outline[_fold_space(title)].add((_page(heading.get("page"), page_count, "toc page"),
                                              _integer(heading.get("level"), 1, "toc level")))
    entries = []
    regions = []
    for index, raw in enumerate(_array(document.get("elements"), "elements.json elements")):
        key = f"element:{index}"
        obj = _object(raw, key)
        kind = obj.get("type")
        page = _page(obj.get("page"), page_count, key)
        bbox = _box(obj.get("bbox"), key, cross_page_code=kind == "code" and obj.get("split_across_pages") is True)
        if kind == "table_region":
            regions.append((page, bbox))
        elif kind == "code":
            entries.append(_code_entry(key, obj, page, bbox, page_count, chains))
        elif kind == "image":
            entry = _image_entry(key, obj, page, bbox, manifest)
            if preserve_captions and obj.get("file") and manifest[obj["file"]][0].get("repeating_decor") is True:
                entry.block = replace(entry.block, metadata={**entry.block.metadata, "repeating_decor": True})
            entries.append(entry)
        elif kind in ("heading", "banner", "paragraph", "caption"):
            text = _string(obj.get("text"), key)
            entry = _located(key, "caption" if kind == "caption" else "prose", text, page, bbox, role=kind)
            if kind == "heading":
                entry.level = _integer(obj.get("level"), 1, key)
            if preserve_captions:
                matches = outline.get(_fold_space(text), ())
                meta = dict(entry.block.metadata)
                if matches:
                    meta["toc_match"] = True
                if entry.level is not None:
                    meta["level"] = entry.level
                    if (page, entry.level) in matches:
                        meta["outline_page"] = page
                entry.block = replace(entry.block, metadata=meta)
            entries.append(entry)
        else:
            raise ValueError(f"{key}: unknown element type {kind!r}")
    _require(not chains, f"unmatched code continuity records: {[chain['block_id'] for chain in chains.values()]}")
    tables = _normalized_tables(_read(root, "tables.normalized.json"), page_count, document.get("pdf"), regions)
    if preserve_captions:
        for entry, table in tables:
            meta = dict(entry.block.metadata)
            for field in ("caption", "lead_in"):
                if isinstance(table.get(field), str) and table[field].strip():
                    meta[f"artifact_{field}"] = table[field]
            if "caption_source" in table:
                meta["caption_source"] = {key: table["caption_source"][key] for key in ("page", "bbox")}
            entry.block = replace(entry.block, metadata=meta)
    else:
        entries = _attach_captions(entries, tables)
    entries.extend(entry for entry, _ in tables)
    # The original element sequence is the tie-breaker; tables are inserted at
    # their first geometry, never where their continuation or caption is found.
    entries.sort(key=lambda entry: (entry.page, entry.bbox[1]))
    stack: list[tuple[int, str]] = []
    result = []
    for entry in entries:
        if entry.level is not None:
            while stack and stack[-1][0] >= entry.level:
                stack.pop()
            stack.append((entry.level, entry.block.text))
        result.append(replace(entry.block, title_path=tuple(title for _, title in stack)))
    return result
