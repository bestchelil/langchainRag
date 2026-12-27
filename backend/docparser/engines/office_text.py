"""本地简单文本与 Office 解析引擎（参考 WeKnora SimpleFormatReader + 本地 Office/图片解析）。"""

from __future__ import annotations

import csv
import io
import json
import re
from html.parser import HTMLParser
from pathlib import Path

from backend.docparser.config import ParserConfig
from backend.docparser.exceptions import InvalidDocumentError, UnsupportedFormatError
from backend.docparser.models import ParsedBlock, ParsedDocument, ParsedImage, SourceSpan
from backend.docparser.validator import ValidatedInput

_IMAGE_MIME_BY_EXT = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
    ".tiff": "image/tiff",
}

SIMPLE_EXTENSIONS = frozenset(
    {
        ".txt",
        ".md",
        ".markdown",
        ".csv",
        ".json",
        ".png",
        ".jpg",
        ".jpeg",
        ".webp",
        ".gif",
        ".bmp",
        ".tiff",
    }
)


class _HtmlTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._skip_depth = 0
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in {"script", "style"}:
            self._skip_depth += 1
        elif t in {"p", "br", "div", "li", "h1", "h2", "h3", "h4", "tr"}:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in {"script", "style"} and self._skip_depth > 0:
            self._skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            self._parts.append(data)

    def text(self) -> str:
        joined = "".join(self._parts)
        return re.sub(r"\n{3,}", "\n\n", joined).strip()


def _decode_text_bytes(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _parse_text(item: ValidatedInput, *, engine_name: str = "local-text") -> ParsedDocument:
    text = _decode_text_bytes(item.content).strip()
    if not text:
        raise InvalidDocumentError("文本文档内容为空")
    span = SourceSpan(0, len(text), json.dumps({"type": "text", "page": 1}))
    block = ParsedBlock(block_type="text", content=text, page=1, start=0, end=len(text))
    return ParsedDocument(
        markdown=text,
        metadata={"engine": engine_name},
        sources=(span,),
        images=(),
        blocks=(block,),
        source_sha256=item.sha256,
    )


def _parse_csv(item: ValidatedInput, *, engine_name: str = "simple") -> ParsedDocument:
    raw_text = _decode_text_bytes(item.content).strip()
    if not raw_text:
        raise InvalidDocumentError("CSV 文档内容为空")
    reader = csv.reader(io.StringIO(raw_text))
    rows = [
        [cell.strip().replace("\n", " ").replace("|", "\\|") for cell in row]
        for row in reader
        if any(cell.strip() for cell in row)
    ]
    if not rows:
        raise InvalidDocumentError("CSV 文档未提取到有效单元格")
    width = max(len(r) for r in rows)
    norm = [r + [""] * (width - len(r)) for r in rows]
    lines = [
        "| " + " | ".join(norm[0]) + " |",
        "| " + " | ".join("---" for _ in norm[0]) + " |",
        *("| " + " | ".join(r) + " |" for r in norm[1:]),
    ]
    markdown = "\n".join(lines)
    span = SourceSpan(0, len(markdown), json.dumps({"type": "csv", "page": 1}))
    return ParsedDocument(
        markdown=markdown,
        metadata={"engine": engine_name, "row_count": str(len(rows))},
        sources=(span,),
        images=(),
        blocks=(
            ParsedBlock(block_type="table", content=markdown, page=1, start=0, end=len(markdown)),
        ),
        source_sha256=item.sha256,
    )


def _parse_json(item: ValidatedInput, *, engine_name: str = "simple") -> ParsedDocument:
    raw_text = _decode_text_bytes(item.content).strip()
    if not raw_text:
        raise InvalidDocumentError("JSON 文档内容为空")
    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise InvalidDocumentError("JSON 文件语法无效") from exc
    pretty = json.dumps(parsed, ensure_ascii=False, indent=2)
    markdown = f"```json\n{pretty}\n```"
    span = SourceSpan(0, len(markdown), json.dumps({"type": "json", "page": 1}))
    return ParsedDocument(
        markdown=markdown,
        metadata={"engine": engine_name},
        sources=(span,),
        images=(),
        blocks=(
            ParsedBlock(block_type="code", content=markdown, page=1, start=0, end=len(markdown)),
        ),
        source_sha256=item.sha256,
    )


def _parse_html(item: ValidatedInput) -> ParsedDocument:
    parser = _HtmlTextExtractor()
    parser.feed(_decode_text_bytes(item.content))
    parser.close()
    text = parser.text()
    if not text:
        raise InvalidDocumentError("HTML 文档未提取到有效文本")
    span = SourceSpan(0, len(text), json.dumps({"type": "html", "page": 1}))
    block = ParsedBlock(block_type="text", content=text, page=1, start=0, end=len(text))
    return ParsedDocument(
        markdown=text,
        metadata={"engine": "local-html"},
        sources=(span,),
        images=(),
        blocks=(block,),
        source_sha256=item.sha256,
    )


def _docx_heading_prefix(style_name: str) -> tuple[str, int | None]:
    low = style_name.strip().lower()
    if low.startswith("heading "):
        suffix = low.removeprefix("heading ").strip()
        if suffix.isdigit():
            lvl = max(1, min(int(suffix), 6))
            return ("#" * lvl + " "), lvl
    return "", None


def _parse_docx(item: ValidatedInput) -> ParsedDocument:
    from docx import Document

    try:
        doc = Document(io.BytesIO(item.content))
    except Exception as exc:
        raise InvalidDocumentError("DOCX 文件结构损坏") from exc

    parts: list[str] = []
    blocks: list[ParsedBlock] = []
    spans: list[SourceSpan] = []
    cursor = 0

    def _append_piece(btype: str, text: str, level: int | None = None) -> None:
        nonlocal cursor
        if parts:
            parts.append("\n\n")
            cursor += 2
        start = cursor
        parts.append(text)
        cursor += len(text)
        loc = json.dumps({"type": "docx", "page": 1, "block_type": btype})
        spans.append(SourceSpan(start=start, end=cursor, locator_json=loc))
        blocks.append(
            ParsedBlock(
                block_type=btype,  # type: ignore[arg-type]
                content=text,
                page=1,
                heading_level=level,
                start=start,
                end=cursor,
            )
        )

    for para in doc.paragraphs:
        txt = para.text.strip()
        if not txt:
            continue
        style_name = para.style.name if para.style and para.style.name else ""
        prefix, level = _docx_heading_prefix(style_name)
        _append_piece("title" if level else "text", f"{prefix}{txt}", level=level)

    for table in doc.tables:
        rows = [[cell.text.strip().replace("\n", " ") for cell in row.cells] for row in table.rows]
        if not rows:
            continue
        md_rows = [
            "| " + " | ".join(rows[0]) + " |",
            "| " + " | ".join("---" for _ in rows[0]) + " |",
            *("| " + " | ".join(r) + " |" for r in rows[1:]),
        ]
        _append_piece("table", "\n".join(md_rows))

    markdown = "".join(parts)
    if not markdown.strip():
        raise InvalidDocumentError("DOCX 文档未提取到有效文本")
    return ParsedDocument(
        markdown=markdown,
        metadata={"engine": "local-docx"},
        sources=tuple(spans),
        images=(),
        blocks=tuple(blocks),
        source_sha256=item.sha256,
    )


def _parse_xlsx(item: ValidatedInput) -> ParsedDocument:
    try:
        import openpyxl  # type: ignore[missing-import]
    except ImportError as exc:
        raise UnsupportedFormatError(
            "本地缺少 openpyxl，无法解析 Excel；请安装 openpyxl 或启用外部 docreader"
        ) from exc

    try:
        wb = openpyxl.load_workbook(io.BytesIO(item.content), read_only=True, data_only=True)
    except Exception as exc:
        raise InvalidDocumentError("XLSX 文件损坏或无法读取") from exc

    sections: list[str] = []
    try:
        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            rows = [
                ["" if c is None else str(c).strip().replace("\n", " ") for c in row]
                for row in ws.iter_rows(values_only=True)
            ]
            rows = [r for r in rows if any(r)]
            if not rows:
                continue
            width = max(len(r) for r in rows)
            norm = [r + [""] * (width - len(r)) for r in rows]
            lines = [
                f"## {sheet_name}",
                "",
                "| " + " | ".join(norm[0]) + " |",
                "| " + " | ".join("---" for _ in norm[0]) + " |",
                *("| " + " | ".join(r) + " |" for r in norm[1:]),
            ]
            sections.append("\n".join(lines))
    finally:
        wb.close()

    markdown = "\n\n".join(sections)
    if not markdown.strip():
        raise InvalidDocumentError("XLSX 文档未提取到有效单元格")
    span = SourceSpan(0, len(markdown), json.dumps({"type": "xlsx", "page": 1}))
    return ParsedDocument(
        markdown=markdown,
        metadata={"engine": "local-openpyxl"},
        sources=(span,),
        images=(),
        blocks=(
            ParsedBlock(block_type="table", content=markdown, page=1, start=0, end=len(markdown)),
        ),
        source_sha256=item.sha256,
    )


def _parse_image(item: ValidatedInput, *, engine_name: str = "local-image") -> ParsedDocument:
    ext = item.resolved_ext()
    mime = _IMAGE_MIME_BY_EXT[ext]
    name = Path(item.filename).name
    safe_ref = f"upload/{name}"
    md = f"![{Path(name).stem}]({safe_ref})"
    image = ParsedImage(
        filename=name,
        original_ref=safe_ref,
        mime_type=mime,
        storage_key="",
        data=item.content,
    )
    span = SourceSpan(0, len(md), json.dumps({"type": "image", "page": 1}))
    return ParsedDocument(
        markdown=md,
        metadata={"engine": engine_name, "image_source_type": "standalone_image"},
        sources=(span,),
        images=(image,),
        blocks=(ParsedBlock(block_type="image", content=md, page=1, start=0, end=len(md)),),
        source_sha256=item.sha256,
    )


class SimpleFormatEngine:
    """WeKnora SimpleFormatReader 的 Python 对等实现：纯文本/CSV/JSON/图片零外部依赖解析。"""

    def parse(self, item: ValidatedInput, config: ParserConfig) -> ParsedDocument:
        _ = config
        ext = item.resolved_ext()
        if ext in {".txt", ".md", ".markdown"}:
            return _parse_text(item, engine_name="simple")
        if ext == ".csv":
            return _parse_csv(item, engine_name="simple")
        if ext == ".json":
            return _parse_json(item, engine_name="simple")
        if ext in _IMAGE_MIME_BY_EXT:
            return _parse_image(item, engine_name="simple")
        raise UnsupportedFormatError(f"SimpleFormatEngine 不支持扩展名: {ext}")


class OfficeTextLocalEngine:
    """本地非 PDF 格式统一解析引擎。"""

    def parse(self, item: ValidatedInput, config: ParserConfig) -> ParsedDocument:
        _ = config
        ext = item.resolved_ext()
        if ext in {".txt", ".md", ".markdown"}:
            return _parse_text(item)
        if ext == ".csv":
            return _parse_csv(item, engine_name="local-csv")
        if ext == ".json":
            return _parse_json(item, engine_name="local-json")
        if ext in {".html", ".htm"}:
            return _parse_html(item)
        if ext == ".docx":
            return _parse_docx(item)
        if ext in {".xlsx", ".xlsm"}:
            return _parse_xlsx(item)
        if ext in _IMAGE_MIME_BY_EXT:
            return _parse_image(item)
        raise UnsupportedFormatError(
            f"本地引擎暂不支持扩展名 {ext}，请配置 docreader / markitdown / mineru 引擎"
        )
