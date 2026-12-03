"""Extract a local text-layer PDF into the artifact contract used by structured-v2.

No OCR, document-specific overrides or inferred cross-page joins. Run from the
repository root: python -m pdf_analysis.scripts.build_structured_bundle --pdf FILE --out-dir DIR
"""
from __future__ import annotations

import argparse
import hashlib
import inspect
import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

import pymupdf as fitz
from pymupdf.table import find_tables as native_find_tables

from backend.app.services.structured_bundle import load_structured_bundle

Box = tuple[float, float, float, float]
CAPTION = re.compile(r"^(图|表|fig(?:ure)?\.?|table)\s*\d+(?:\s*[.．-]\s*\d+)*(?:\s+|[:：]|$)", re.I)
# Bypass optional learned layout gating for evidence from physical rules.
TABLE_OPTIONS = {"use_layout": False} if "use_layout" in inspect.signature(native_find_tables).parameters else {}
CODE = re.compile(r"[{};]|^\s*(?:#\s*\w+|//|/\*|\*/)|\w\s*\([^)]*\)|(?:==|->|\+\+|\+=)")


def _fold(text: str) -> str:
    return "".join(text.split())


def _chars(text: str) -> Counter[str]:
    return Counter(_fold(text))


def _order(box: Box) -> tuple[float, float]:
    return box[1], box[0]


def _union(boxes: list[Box]) -> Box:
    return min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)


def _inside(box: Box, target: Box, tol: float = 0) -> bool:
    return all(box[i] >= target[i] - tol if i < 2 else box[i] <= target[i] + tol for i in range(4))


def _intersects(a: Box, b: Box) -> bool:
    return min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1])


def _mid_inside(box: Box, target: Box) -> bool:
    return all(target[i] <= (box[i] + box[i + 2]) / 2 <= target[i + 2] for i in range(2))


@dataclass(frozen=True)
class Line:
    text: str
    box: Box
    block: int
    monospaced: int
    size: float

    @property
    def is_mono(self) -> bool:
        return self.monospaced >= len(_fold(self.text)) / 2


def _page_text(blocks: list[dict]) -> list[Line]:
    lines = []
    for index, block in enumerate(blocks):
        if block["type"] != 0:
            continue
        for raw in block["lines"]:
            text = "".join(s["text"] for s in raw["spans"])
            if text.strip():
                box = tuple(raw["bbox"])
                if box[0] >= box[2]:  # A zero-width glyph still has a source coordinate.
                    box = (box[0], box[1], box[0] + .001, box[3])
                lines.append(Line(text, box, index, sum(len(_fold(s["text"])) for s in raw["spans"]
                                                       if s["flags"] & fitz.TEXT_FONT_MONOSPACED),
                                  max(s["size"] for s in raw["spans"])))
    return sorted(lines, key=lambda line: _order(line.box))


def _outline_matches(lines: list[Line], outline: list[dict]) -> dict[int, tuple[int, int]]:
    """Match a unique printed destination on the exact bookmarked page."""
    matches = {}
    claimed = set()
    keys = Counter(_fold(entry["title"]) for entry in outline)
    for entry in outline:
        key = _fold(entry["title"])
        if keys[key] != 1:
            continue
        candidates = []
        for i, line in enumerate(lines):
            text = _fold(line.text)
            j = i + 1
            while text != key and key.startswith(text) and j < len(lines) and lines[j].block == line.block:
                text += _fold(lines[j].text)
                j += 1
            if text == key:
                candidates.append((i, j))
        if len(candidates) == 1:
            start, end = candidates[0]
            span = set(range(start, end))
            if not claimed.intersection(span):
                matches[start] = end, entry["level"]
                claimed.update(span)
    return matches


def _stroke_paths(drawings: list[dict]) -> list[dict]:
    """Select axis-aligned rules; represent thin fills by a single centerline."""
    paths = []
    horizontal, vertical = set(), set()
    for drawing in drawings:
        items = []
        for item in drawing["items"]:
            op = item[0]
            if op == "re":
                rect = fitz.Rect(item[1]).normalize()
                if drawing["type"] == "f":
                    if rect.width >= 5 and rect.height <= 1.5:
                        mid = (rect.y0 + rect.y1) / 2
                        a, b = fitz.Point(rect.x0, mid), fitz.Point(rect.x1, mid)
                    elif rect.height >= 5 and rect.width <= 1.5:
                        mid = (rect.x0 + rect.x1) / 2
                        a, b = fitz.Point(mid, rect.y0), fitz.Point(mid, rect.y1)
                    else:
                        continue
                else:
                    if rect.width >= 5 and rect.height >= 5:
                        horizontal.update((round(rect.y0), round(rect.y1)))
                        vertical.update((round(rect.x0), round(rect.x1)))
                        items.append(item)
                    continue
            elif op == "l" and drawing["type"] in ("s", "fs"):
                a, b = item[1:3]
            else:
                continue
            if abs(a.y - b.y) <= 1 and abs(a.x - b.x) >= 5:
                horizontal.add(round((a.y + b.y) / 2))
            elif abs(a.x - b.x) <= 1 and abs(a.y - b.y) >= 5:
                vertical.add(round((a.x + b.x) / 2))
            else:
                continue
            items.append(("l", a, b))
        if items:
            paths.append({**drawing, "type": "s", "width": drawing.get("width") or .1, "items": items})
    # A 2x2 ruled candidate needs at least three distinct positions on each axis.
    return paths if len(horizontal) >= 3 and len(vertical) >= 3 else []


def _table_parts(table, pno: int) -> tuple[Box, list[dict], int] | None:
    if table.row_count < 2 or table.col_count < 2:
        return None
    rows = []
    cols = table.col_count
    for index, (row, texts) in enumerate(zip(table.rows, table.extract(), strict=True)):
        cells, spans = [], []
        for box, text in zip(row.cells, texts, strict=True):
            if box is None:
                if not cells:  # Rowspan or unresolved leading grid position.
                    return None
                spans[-1] += 1
            else:
                cells.append(text or "")
                spans.append(1)
        if sum(spans) != cols:
            return None
        # A horizontal span must be supported by this cell's actual right edge.
        physical = [(i, box) for i, box in enumerate(row.cells) if box is not None]
        for (column, box), span in zip(physical, spans, strict=True):
            if span > 1:
                next_x = next((other[0] for i, other in physical if i == column + span), table.bbox[2])
                if abs(box[2] - next_x) > 1.1:
                    return None
        rows.append(dict(page=pno, row=index, y0=row.bbox[1], y1=row.bbox[3], cells=cells, col_spans=spans))
    if sum(any(cell.strip() for cell in row["cells"]) for row in rows) < 2:
        return None
    if any(left["y1"] > right["y0"] + 1.1 for left, right in zip(rows, rows[1:])):
        return None
    return tuple(table.bbox), rows, cols


# The native table extractor can place underscores on a second line even
# when the PDF text layer puts them inside a single identifier.
_DETACHED_UNDERSCORES = re.compile(
    r"([A-Za-z][A-Za-z0-9]*(?:[ \t]+[A-Za-z0-9]+)+(?:\(\))?)\r?\n[ \t]*(_(?:[ \t]*_)*)"
)


def _restore_cell_identifier(text: str, box: Box, raw_lines: list[dict]) -> str:
    match = _DETACHED_UNDERSCORES.fullmatch(text.strip())
    if not match:
        return text
    words, underscores = match.groups()
    expected = "_".join(words.split())
    if expected.count("_") != underscores.count("_"):
        return text

    glyphs = None
    for line in raw_lines:
        if not _intersects(line["bbox"], box):
            continue
        local = [char for span in line["spans"] for char in span["chars"]
                 if _intersects(char["bbox"], box) or _mid_inside(char["bbox"], box)]
        if not any(char["c"].strip() for char in local):
            continue
        # Don't join two raw text lines, read rotated text, or borrow glyphs
        # whose boxes cross a neighboring cell's border.
        if glyphs is not None or line["wmode"] != 0 or tuple(line["dir"]) != (1.0, 0.0):
            return text
        glyphs = [char for char in local if char["c"].strip()]
        if any(not _inside(char["bbox"], box) for char in glyphs):
            return text
        if "".join(char["c"] for char in local).strip() != expected:
            return text

    if not glyphs:
        return text
    baselines = [char["origin"][1] for char in glyphs]
    if max(baselines) - min(baselines) > .25:
        return text
    for left, right in zip(glyphs, glyphs[1:]):
        a, b = left["bbox"], right["bbox"]
        # Allow small kerning offsets, but require sequential, nearly touching
        # glyph boxes rather than a join across a visual word or column gap.
        if (right["origin"][0] <= left["origin"][0] or
                abs(b[0] - a[2]) > .25 * min(a[2] - a[0], b[2] - b[0])):
            return text
    return expected if _chars(expected) == _chars(text) else text


def _page_tables(page, lines: list[Line], drawings: list[dict], issues: Counter) -> list[tuple[dict, set[int]]]:
    paths = _stroke_paths(drawings)
    if not paths or not lines:
        return []
    pno = page.number + 1
    accepted = []
    excluded: set[int] = set()
    raw_lines = None
    # Run only against ruled geometry; a text-alignment strategy can convert a
    # paragraph, TOC, or source listing into a fictitious data table.
    try:
        finder = page.find_tables(strategy="lines_strict", paths=paths, **TABLE_OPTIONS)
        if finder is None:
            issues["table_detector_returned_no_result"] += 1
            return []
        tables = finder.tables
    except (ValueError, RuntimeError) as exc:
        issues[f"table_detector_error:{type(exc).__name__}"] += 1
        return []
    for candidate in sorted(tables, key=lambda t: _order(t.bbox)):
        parsed = _table_parts(candidate, pno)
        if parsed is None:
            issues["table_candidate_unresolved_grid"] += 1
            continue
        box, rows, cols = parsed
        indexes = {i for i, line in enumerate(lines) if _mid_inside(line.box, box)}
        if excluded.intersection(indexes):
            issues["table_candidate_overlaps_accepted"] += 1
            continue
        # If cells don't account for all characters in all source lines, keep
        # the source text as text. This guards against malformed grids/rowspans.
        if (not indexes or any(not _inside(lines[i].box, box, 2) for i in indexes)
                or _chars("".join(lines[i].text for i in sorted(indexes))) !=
                _chars("".join(cell for row in rows for cell in row["cells"]))):
            issues["table_candidate_text_not_reconciled"] += 1
            continue
        # Only infer a header if PyMuPDF reports the first physical row as its
        # internal header and the next row is not identical.
        header = rows[0]["cells"] if (not candidate.header.external and
                                     candidate.header.names == rows[0]["cells"] and
                                     rows[0]["cells"] != rows[1]["cells"]) else []
        # Native text must pass reconciliation before any optional repair.
        for row, native_row in zip(rows, candidate.rows, strict=True):
            cell_boxes = (cell for cell in native_row.cells if cell is not None)
            for col, (cell, cell_box) in enumerate(zip(row["cells"], cell_boxes, strict=True)):
                if not _DETACHED_UNDERSCORES.fullmatch(cell.strip()):
                    continue
                if raw_lines is None:
                    flags = fitz.TEXTFLAGS_RAWDICT & ~fitz.TEXT_PRESERVE_IMAGES
                    raw_lines = [line for block in page.get_text("rawdict", flags=flags)["blocks"]
                                 if block["type"] == 0 for line in block["lines"]]
                row["cells"][col] = _restore_cell_identifier(cell, cell_box, raw_lines)
        entry = dict(id=f"p{pno}-table{len(accepted) + 1}", pages=[pno], n_cols=cols,
                     bbox_per_page=[dict(page=pno, bbox=box, n_rows=len(rows))],
                     header=header, rows=rows, n_rows_total=len(rows),
                     continuity=dict(continuity="ok", cross_page=False, pages=[pno]))
        accepted.append((entry, indexes))
        excluded.update(indexes)
    return accepted


def _shade_rules(drawings: list[dict], page_width: float) -> list[Box]:
    # Background color is corroboration only; a shaded prose callout is not code.
    return [tuple(d["rect"]) for d in drawings if d.get("fill") and
            max(d["fill"]) - min(d["fill"]) < .03 and .45 < d["fill"][0] < .99 and
            d["rect"].width >= page_width * .25 and d["rect"].height >= 5]


def _code_groups(lines: list[Line], excluded: set[int], shades: list[Box]) -> list[tuple[list[int], str]]:
    runs: list[list[int]] = []
    for i, line in enumerate(lines):
        if i in excluded or not (line.is_mono or any(_mid_inside(line.box, shade) for shade in shades)):
            continue
        if runs and i == runs[-1][-1] + 1:
            prev = lines[i - 1]
            if 0 <= line.box[1] - prev.box[1] <= max(line.size, prev.size) * 2.6:
                runs[-1].append(i)
                continue
        runs.append([i])
    result = []
    for run in runs:
        members = [lines[i] for i in run]
        if not (any(line.is_mono and CODE.search(line.text) for line in members) and
                (len(run) >= 2 or any(_mid_inside(members[0].box, shade) for shade in shades))):
            continue
        text = []
        prev = None
        for line in members:
            # Keep the PDF text, without reconstructing missing indentation.
            # Glue same-row fragments with a separator, otherwise keep a newline.
            if prev and abs(prev.box[1] - line.box[1]) <= 2 and not _intersects(prev.box, line.box):
                text[-1] += " " + line.text
            else:
                text.append(line.text)
            prev = line
        result.append((run, "\n".join(text)))
    return result


def _save_images(blocks: list[dict], root: Path, pno: int, manifest: dict, issues: Counter) -> list[dict]:
    elements = []
    for block in blocks:
        if block["type"] != 1:
            continue
        box = tuple(block["bbox"])
        if box[0] >= box[2] or box[1] >= box[3]:
            # A zero/negative-footprint placement has no visible area and no
            # searchable content; skip it instead of aborting the whole build.
            issues["image_degenerate_placement"] += 1
            continue
        data, ext = block["image"], block["ext"].lower()
        if block.get("mask"):
            pix, mask = fitz.Pixmap(data), fitz.Pixmap(block["mask"])
            if pix.alpha:
                pix = fitz.Pixmap(pix, 0)
            if pix.colorspace and pix.colorspace.n > 3:
                pix = fitz.Pixmap(fitz.csRGB, pix)
            if (pix.width, pix.height) == (mask.width, mask.height):
                data, ext = fitz.Pixmap(pix, mask).tobytes("png"), "png"
            else:
                # Preserve source image bytes rather than resample unsupported masks.
                issues["image_mask_dimensions_mismatch"] += 1
        if not re.fullmatch(r"[a-z0-9]+", ext):
            raise ValueError(f"page {pno}: invalid embedded image extension {ext!r}")
        digest = hashlib.sha256(data).hexdigest()
        name = f"images/{digest}.{ext}"
        if name not in manifest:
            (root / name).write_bytes(data)
            manifest[name] = dict(file=name, width=block["width"], height=block["height"], digest=digest,
                                  pages=[], bboxes=[])
        manifest[name]["pages"].append(pno)
        manifest[name]["bboxes"].append(box)
        elements.append(dict(type="image", page=pno, bbox=box, file=name))
    return elements


def _render_page(page, root: Path, outline: list[dict], manifest: dict) -> tuple[list[dict], list[dict], dict]:
    pno = page.number + 1
    blocks = page.get_text("dict")["blocks"]
    lines = _page_text(blocks)
    headings = _outline_matches(lines, outline)
    heading_lines = {i for start, (end, _) in headings.items() for i in range(start, end)}
    caps = {i for i, line in enumerate(lines) if CAPTION.match(line.text.strip())} - heading_lines
    issues: Counter = Counter()
    drawings = page.get_drawings()
    accepted = _page_tables(page, lines, drawings, issues)
    tables = []
    table_line_indexes: set[int] = set()
    elements = _save_images(blocks, root, pno, manifest, issues)
    for table, indexes in accepted:
        if indexes & (heading_lines | caps):
            issues["table_candidate_contains_heading_or_caption"] += 1
            continue
        box = table["bbox_per_page"][0]["bbox"]
        # Only use an unambiguous directly adjacent below-table caption as
        # corroboration. Unbound captions remain separate textual evidence.
        possible = [i for i in caps if lines[i].text.lstrip().startswith("表") and
                    -1.1 <= lines[i].box[1] - box[3] <= 12 and _mid_inside(lines[i].box,
                        (box[0], lines[i].box[1], box[2], lines[i].box[3])) and
                    not any(j not in indexes and j != i and box[3] - 1.1 <= ln.box[1] < lines[i].box[1]
                            and min(ln.box[2], box[2]) > max(ln.box[0], box[0]) for j, ln in enumerate(lines))]
        if len(possible) == 1:
            line = lines[possible[0]]
            table.update(caption=line.text.strip(), caption_source=dict(page=pno, bbox=line.box))
        tables.append(table)
        table_line_indexes.update(indexes)
        elements.append(dict(type="table_region", page=pno, bbox=box))
    code = dict((ids[0], (ids, text)) for ids, text in _code_groups(
        lines, table_line_indexes | heading_lines | caps, _shade_rules(drawings, page.rect.width)))

    def add(kind: str, text: str, ids: list[int], **fields):
        elements.append(dict(type=kind, page=pno, bbox=_union([lines[i].box for i in ids]), text=text, **fields))

    i = 0
    while i < len(lines):
        if i in table_line_indexes:
            i += 1
        elif i in headings:
            end, level = headings[i]
            add("heading", " ".join(line.text.strip() for line in lines[i:end]), list(range(i, end)), level=level)
            i = end
        elif i in caps:
            add("caption", lines[i].text.strip(), [i])
            i += 1
        elif i in code:
            ids, text = code[i]
            add("code", text, ids, pages=[pno], split_across_pages=False)
            i = ids[-1] + 1
        else:
            end = i + 1
            while (end < len(lines) and end not in table_line_indexes | heading_lines | caps and end not in code
                   and lines[end].block == lines[i].block and lines[end].box[1] >= lines[end - 1].box[3] - 4
                   and lines[end].box[1] - lines[end - 1].box[3] <= max(5, lines[end].size * .8)):
                end += 1
            add("paragraph", "\n".join(line.text.strip() for line in lines[i:end]), list(range(i, end)))
            i = end
    source = _chars("".join(line.text for line in lines))
    exported = _chars("".join(el.get("text", "") for el in elements) +
                      "".join(cell for t in tables for row in t["rows"] for cell in row["cells"]))
    if source != exported:
        raise ValueError(f"page {pno}: extracted text does not reconcile with source characters")
    page_stat = dict(page=pno, source_text_lines=len(lines), table_text_lines=len(table_line_indexes),
                     source_nonwhitespace_chars=source.total(), exported_nonwhitespace_chars=exported.total(),
                     outline_entries=len(outline), types=Counter(el["type"] for el in elements), issues=issues)
    return sorted(elements, key=lambda el: _order(el["bbox"])), tables, page_stat


def _margin_key(box: Box, text: str) -> tuple:
    return text, *(round(v / 3) for v in box)


def _mark_decor(elements: list[dict], manifest: dict, bounds: dict[int, Box]) -> int:
    margin_pages = defaultdict(set)

    def margin(page: int, box: Box) -> bool:
        _, y0, _, y1 = bounds[page]
        return box[3] < y0 + (y1 - y0) * .10 or box[1] > y1 - (y1 - y0) * .10

    for el in elements:
        if el["type"] == "paragraph" and margin(el["page"], el["bbox"]):
            margin_pages[_margin_key(el["bbox"], _fold(el["text"]))].add(el["page"])
    changed = 0
    for el in elements:
        if (el["type"] == "paragraph" and margin(el["page"], el["bbox"]) and
                len(margin_pages[_margin_key(el["bbox"], _fold(el["text"]))]) >= 3):
            el["type"] = "banner"
            changed += 1
    for asset in manifest.values():
        placements = list(zip(asset["pages"], asset["bboxes"], strict=True))
        keys = {_margin_key(box, "") for _, box in placements}
        if (len(set(asset["pages"])) >= 3 and len(keys) == 1 and all(margin(p, box) for p, box in placements)):
            asset["repeating_decor"] = True
    return changed


def _json(path: Path, data) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8")


def _sha256(path: Path) -> str:
    with path.open("rb") as src:
        return hashlib.file_digest(src, "sha256").hexdigest()


def build_bundle(pdf: Path, out_dir: Path) -> dict:
    """Validate in staging; publish only to a new or empty directory."""
    pdf = pdf.resolve(strict=True)
    out = out_dir.absolute()
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise FileExistsError(f"output must be new or empty: {out}")
    if pdf.suffix.lower() != ".pdf":
        raise ValueError("source must have a .pdf suffix")
    digest = _sha256(pdf)
    out.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".bundle-", dir=out.parent) as temp:
        staged = Path(temp) / "bundle"
        (staged / "images").mkdir(parents=True)
        elements, tables, stats, toc, invalid_outline = [], [], [], [], []
        images = {}
        bounds = {}
        with fitz.open(pdf) as doc:
            if not doc.is_pdf or doc.needs_pass or not doc.page_count:
                raise ValueError("source must be a readable, nonempty PDF")
            count = doc.page_count
            for level, title, page in doc.get_toc():
                entry = dict(level=level, title=title, page=page)
                (toc if 1 <= page <= count and title.strip() else invalid_outline).append(entry)
            by_page = defaultdict(list)
            for entry in toc:
                by_page[entry["page"]].append(entry)
            for page in doc:
                pno = page.number + 1
                bounds[pno] = tuple(page.rect)
                page_elements, page_tables, page_stats = _render_page(page, staged, by_page[pno], images)
                elements.extend(page_elements)
                tables.extend(page_tables)
                stats.append(page_stats)
        if not any(stat["source_text_lines"] for stat in stats):
            raise ValueError("source has no extractable text layer; OCR is not performed")
        if _sha256(pdf) != digest:
            raise ValueError("source PDF changed during extraction")
        banner_lines = _mark_decor(elements, images, bounds)
        # Do not assert continuity. Flag visually close, column-count-compatible
        # adjacent fragments for inspection without changing their physical rows.
        edge_pairs = []
        for left, right in zip(tables, tables[1:]):
            p, q = left["pages"][0], right["pages"][0]
            a, b = left["bbox_per_page"][0]["bbox"], right["bbox_per_page"][0]["bbox"]
            ay, by = bounds[p], bounds[q]
            if (q == p + 1 and left["n_cols"] == right["n_cols"] and
                    abs(a[0] - b[0]) <= 3 and abs(a[2] - b[2]) <= 3 and
                    ay[3] - a[3] <= (ay[3] - ay[1]) * .15 and b[1] - by[1] <= (by[3] - by[1]) * .15):
                edge_pairs.append([left["id"], right["id"]])
        _json(staged / "elements.json", dict(pdf=pdf.name, pdf_sha256=digest, page_count=count,
                                             toc=toc, elements=elements))
        _json(staged / "images.json", list(images.values()))
        _json(staged / "tables.normalized.json", dict(meta=dict(pdf=pdf.name, pages=count), tables=tables))
        _json(staged / "code_continuity.json", [])
        validated = load_structured_bundle(staged, preserve_captions=True)
        issues = Counter()
        for stat in stats:
            issues.update(stat["issues"])
        result = dict(pdf=pdf.name, pdf_sha256=digest, pymupdf_version=fitz.VersionBind, page_count=count,
                      pages_with_text=sum(bool(s["source_text_lines"]) for s in stats),
                      pages_without_text=[s["page"] for s in stats if not s["source_text_lines"]],
                      source_text_lines=sum(s["source_text_lines"] for s in stats),
                      source_nonwhitespace_chars=sum(s["source_nonwhitespace_chars"] for s in stats),
                      exported_nonwhitespace_chars=sum(s["exported_nonwhitespace_chars"] for s in stats),
                      element_types=Counter(el["type"] for el in elements), valid_outline_entries=len(toc),
                      invalid_outline_entries=invalid_outline,
                      matched_outline_headings=sum(s["types"]["heading"] for s in stats),
                      unique_images=len(images), repeated_banner_blocks=banner_lines,
                      repeating_decor_images=sum(row.get("repeating_decor", False) for row in images.values()),
                      extraction_issues=issues, possible_unmerged_table_seams=edge_pairs,
                      code_cross_page_merges=0, table_cross_page_merges=0, validated_blocks=len(validated),
                      per_page=stats)
        _json(staged / "parse_report.json", result)
        if out.exists():
            out.rmdir()  # Only succeeds if still empty; never overwrite a bundle.
        staged.rename(out)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pdf", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    args = parser.parse_args()
    try:
        report = build_bundle(args.pdf, args.out_dir)
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps({k: v for k, v in report.items() if k != "per_page"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
