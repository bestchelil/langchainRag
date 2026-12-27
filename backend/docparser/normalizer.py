"""HTML 表格与 Markdown 文本规范化（参考 WeKnora html_table_normalizer.go）。"""

from __future__ import annotations

import html as html_lib
import re
from html.parser import HTMLParser

_HTML_TABLE_RE = re.compile(r"(?is)<table\b[^>]*>.*?</table>")
_FENCE_RE = re.compile(r"(?s)(?:```|~~~)[^\n]*\n.*?(?:```|~~~)")
_SPAN_ATTR_RE = re.compile(r"""(?i)\b(?:row|col)span\s*=\s*["']?(?:[2-9]|\d{2,})""")
_TR_OPEN_RE = re.compile(r"(?i)<tr\b")
_MD_SEP_RE = re.compile(r"(?m)^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$")
_LAYOUT_ATTRS = frozenset({"style", "class", "align", "valign", "width", "height", "bgcolor"})


class _SimpleTableExtractor(HTMLParser):
    """提取无跨行/跨列合并的简单 HTML 表格行与单元格。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[str]] = []
        self.has_complex_structure = False
        self._in_row = False
        self._in_cell = False
        self._nested_table_depth = 0
        self._current_row: list[str] = []
        self._cell_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t == "table":
            if self.rows or self._in_row:
                self._nested_table_depth += 1
                self.has_complex_structure = True
            return
        if self._nested_table_depth > 0:
            return
        if t == "tr":
            self._in_row = True
            self._current_row = []
        elif t in {"td", "th"} and self._in_row:
            self._in_cell = True
            self._cell_parts = []
        elif self._in_cell:
            if t in {"br", "ul", "ol", "li", "p", "div"}:
                self.has_complex_structure = True
            elif t == "img":
                attr_map = {k.lower(): (v or "") for k, v in attrs}
                src = attr_map.get("src", "").strip()
                alt = attr_map.get("alt", "").strip()
                if src:
                    self._cell_parts.append(f"![{alt}]({src})")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "table" and self._nested_table_depth > 0:
            self._nested_table_depth -= 1
            return
        if self._nested_table_depth > 0:
            return
        if t in {"td", "th"} and self._in_cell:
            cell_text = " ".join("".join(self._cell_parts).split()).replace("|", "\\|")
            self._current_row.append(cell_text)
            self._in_cell = False
        elif t == "tr" and self._in_row:
            if self._current_row:
                self.rows.append(self._current_row)
            self._in_row = False

    def handle_data(self, data: str) -> None:
        if self._in_cell and self._nested_table_depth == 0:
            self._cell_parts.append(data)


class _LayoutAttrStripper(HTMLParser):
    """剥离 HTML 表格的纯样式属性，保留语义结构与合并属性。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self._out: list[str] = []

    def _format_tag(
        self, tag: str, attrs: list[tuple[str, str | None]], *, self_closing: bool
    ) -> str:
        kept: list[str] = []
        for k, v in attrs:
            if k.lower() in _LAYOUT_ATTRS:
                continue
            if v is None:
                kept.append(k)
            else:
                escaped = html_lib.escape(v, quote=True)
                kept.append(f'{k}="{escaped}"')
        attr_str = (" " + " ".join(kept)) if kept else ""
        suffix = " />" if self_closing else ">"
        return f"<{tag}{attr_str}{suffix}"

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._out.append(self._format_tag(tag, attrs, self_closing=False))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._out.append(self._format_tag(tag, attrs, self_closing=True))

    def handle_endtag(self, tag: str) -> None:
        self._out.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        self._out.append(data)

    def handle_entityref(self, name: str) -> None:
        self._out.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        self._out.append(f"&#{name};")

    def handle_comment(self, data: str) -> None:
        self._out.append(f"<!--{data}-->")

    def result(self) -> str:
        return "".join(self._out)


def _strip_html_layout_attrs(fragment: str) -> str:
    stripper = _LayoutAttrStripper()
    stripper.feed(fragment)
    stripper.close()
    return stripper.result()


def _split_html_table_rows(block: str) -> str:
    locs = [m.start() for m in _TR_OPEN_RE.finditer(block)]
    if not locs:
        return block.strip()
    out: list[str] = []
    last = 0
    for pos in locs:
        out.append(block[last:pos])
        if pos == 0 or block[pos - 1] != "\n":
            out.append("\n")
        last = pos
    out.append(block[last:])
    return "".join(out).strip()


def _normalize_one_html_table(block: str) -> str:
    def _fallback() -> str:
        return _split_html_table_rows(_strip_html_layout_attrs(block))

    if _SPAN_ATTR_RE.search(block):
        return _fallback()

    parser = _SimpleTableExtractor()
    try:
        parser.feed(block)
        parser.close()
    except Exception:
        return _fallback()

    if parser.has_complex_structure or not parser.rows:
        return _fallback()

    width = max(len(r) for r in parser.rows)
    if width <= 0:
        return _fallback()
    norm = [r + [""] * (width - len(r)) for r in parser.rows]
    lines = [
        "| " + " | ".join(norm[0]) + " |",
        "| " + " | ".join("---" for _ in norm[0]) + " |",
        *("| " + " | ".join(row) + " |" for row in norm[1:]),
    ]
    converted = "\n".join(lines).strip()
    if not converted or not _MD_SEP_RE.search(converted):
        return _fallback()
    return converted


def _inside_spans(pos: int, spans: list[tuple[int, int]]) -> bool:
    return any(start <= pos < end for start, end in spans)


def normalize_html_tables(markdown: str) -> str:
    """将 OCR/MinerU 产出的内联 HTML <table> 转为 GFM 表格（参考 WeKnora）。

    - 简单表格转为标准 GFM Markdown 表格；
    - 含 rowspan/colspan>1 或复杂嵌套结构的表格剥离布局属性并确保每个 <tr> 独占一行；
    - 围栏代码块内的 HTML 表格保持原样。
    """
    if not markdown or "<table" not in markdown.lower():
        return markdown

    matches = list(_HTML_TABLE_RE.finditer(markdown))
    if not matches:
        return markdown

    fences = [(m.start(), m.end()) for m in _FENCE_RE.finditer(markdown)]
    parts: list[str] = []
    last = 0
    for match in matches:
        start, end = match.span()
        parts.append(markdown[last:start])
        block = match.group(0)
        if _inside_spans(start, fences):
            parts.append(block)
            last = end
            continue
        prefix = "".join(parts).rstrip("\n")
        parts = [prefix, "\n\n", _normalize_one_html_table(block), "\n\n"]
        last = end
        while last < len(markdown) and markdown[last] == "\n":
            last += 1
    parts.append(markdown[last:])
    return "".join(parts)
