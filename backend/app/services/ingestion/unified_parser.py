"""Unified parser: dispatches to WeKnora docreader gRPC or local Python fallbacks."""

from __future__ import annotations

import hashlib
import io
import json
import re
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from backend.app.services import weknora_grpc
from backend.app.services.weknora_reader import ParsedDocument, ParsedImage, SourceSpan

SUPPORTED_UPLOAD_EXTENSIONS = frozenset({
    ".txt",
    ".md",
    ".markdown",
    ".pdf",
    ".docx",
    ".xlsx",
    ".xlsm",
    ".html",
    ".htm",
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
})

_IMAGE_MIME_BY_EXT = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}


class UnsupportedFormatError(ValueError):
    """File extension or payload cannot be parsed by any configured engine."""


class _HtmlTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._skip_depth = 0
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() in {"script", "style"}:
            self._skip_depth += 1
        elif tag.lower() in {"p", "br", "div", "li", "h1", "h2", "h3", "h4", "tr"}:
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


def _parse_text(content: bytes, sha256: str) -> ParsedDocument:
    text = content.decode("utf-8")
    if not text.strip():
        raise UnsupportedFormatError("empty text document")
    span = SourceSpan(start=0, end=len(text), locator_json=json.dumps({"page": 1}))
    return ParsedDocument(
        markdown=text,
        metadata={"engine": "local-text"},
        sources=(span,),
        images=(),
        source_sha256=sha256,
    )


def _parse_pdf_local(content: bytes, sha256: str) -> ParsedDocument:
    import fitz

    doc = fitz.open(stream=content, filetype="pdf")
    parts: list[str] = []
    spans: list[SourceSpan] = []
    cursor = 0
    try:
        for page_idx in range(len(doc)):
            page_text = str(doc[page_idx].get_text("text")).strip()
            if not page_text:
                continue
            if parts:
                parts.append("\n\n")
                cursor += 2
            start = cursor
            parts.append(page_text)
            cursor += len(page_text)
            spans.append(
                SourceSpan(
                    start=start,
                    end=cursor,
                    locator_json=json.dumps({"page": page_idx + 1}),
                )
            )
    finally:
        doc.close()

    markdown = "".join(parts)
    if not markdown.strip():
        raise UnsupportedFormatError("PDF contains no extractable text")
    return ParsedDocument(
        markdown=markdown,
        metadata={"engine": "local-pymupdf"},
        sources=tuple(spans),
        images=(),
        source_sha256=sha256,
    )


def _parse_docx_local(content: bytes, sha256: str) -> ParsedDocument:
    from docx import Document

    doc = Document(io.BytesIO(content))
    lines: list[str] = []
    for para in doc.paragraphs:
        txt = para.text.strip()
        if txt:
            lines.append(txt)
    for table in doc.tables:
        rows = [[cell.text.strip().replace("\n", " ") for cell in row.cells] for row in table.rows]
        if rows:
            lines.append("| " + " | ".join(rows[0]) + " |")
            lines.append("| " + " | ".join("---" for _ in rows[0]) + " |")
            for row in rows[1:]:
                lines.append("| " + " | ".join(row) + " |")
    markdown = "\n\n".join(lines)
    if not markdown.strip():
        raise UnsupportedFormatError("DOCX contains no extractable text")
    span = SourceSpan(start=0, end=len(markdown), locator_json=json.dumps({"page": 1}))
    return ParsedDocument(
        markdown=markdown,
        metadata={"engine": "local-docx"},
        sources=(span,),
        images=(),
        source_sha256=sha256,
    )


def _parse_xlsx_local(content: bytes, sha256: str) -> ParsedDocument:
    try:
        import openpyxl  # type: ignore[missing-import]
    except ImportError as exc:
        raise UnsupportedFormatError("openpyxl is required to parse Excel files") from exc

    wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    sections: list[str] = []
    try:
        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            rows = [
                ["" if cell is None else str(cell).strip().replace("\n", " ") for cell in row]
                for row in ws.iter_rows(values_only=True)
            ]
            rows = [r for r in rows if any(r)]
            if not rows:
                continue
            width = max(len(r) for r in rows)
            norm = [r + [""] * (width - len(r)) for r in rows]
            table_lines = [f"## {sheet_name}", ""]
            table_lines.append("| " + " | ".join(norm[0]) + " |")
            table_lines.append("| " + " | ".join("---" for _ in norm[0]) + " |")
            for row in norm[1:]:
                table_lines.append("| " + " | ".join(row) + " |")
            sections.append("\n".join(table_lines))
    finally:
        wb.close()

    markdown = "\n\n".join(sections)
    if not markdown.strip():
        raise UnsupportedFormatError("XLSX contains no extractable cells")
    span = SourceSpan(start=0, end=len(markdown), locator_json=json.dumps({"page": 1}))
    return ParsedDocument(
        markdown=markdown,
        metadata={"engine": "local-openpyxl"},
        sources=(span,),
        images=(),
        source_sha256=sha256,
    )


def _parse_html_local(content: bytes, sha256: str) -> ParsedDocument:
    parser = _HtmlTextExtractor()
    parser.feed(content.decode("utf-8", errors="replace"))
    parser.close()
    text = parser.text()
    if not text:
        raise UnsupportedFormatError("HTML contains no extractable text")
    span = SourceSpan(start=0, end=len(text), locator_json=json.dumps({"page": 1, "type": "html"}))
    return ParsedDocument(
        markdown=text,
        metadata={"engine": "local-html"},
        sources=(span,),
        images=(),
        source_sha256=sha256,
    )


def _parse_image_local(content: bytes, *, filename: str, ext: str, sha256: str) -> ParsedDocument:
    mime = _IMAGE_MIME_BY_EXT[ext]
    safe_ref = f"upload/{Path(filename).name}"
    md = f"![{Path(filename).stem}]({safe_ref})"
    image = ParsedImage(
        filename=Path(filename).name,
        original_ref=safe_ref,
        mime_type=mime,
        storage_key="",
        data=content,
    )
    span = SourceSpan(start=0, end=len(md), locator_json=json.dumps({"page": 1, "type": "image"}))
    return ParsedDocument(
        markdown=md,
        metadata={"engine": "local-image"},
        sources=(span,),
        images=(image,),
        source_sha256=sha256,
    )


def parse_document_bytes(
    content: bytes,
    *,
    filename: str,
    settings: Any,
    engine: str | None = None,
) -> ParsedDocument:
    """Parse raw document bytes via WeKnora docreader gRPC or local Python fallback."""
    if not content:
        raise UnsupportedFormatError("empty document bytes")

    chosen_engine = engine or getattr(settings, "docreader_engine", "builtin")
    docreader_addr = getattr(settings, "docreader_address", "").strip()
    docreader_proto = getattr(settings, "docreader_proto_dir", "").strip()
    if docreader_addr and docreader_proto and chosen_engine != "local":
        protocol = weknora_grpc.load_protocol(Path(docreader_proto))
        return weknora_grpc.parse_bytes(
            docreader_addr,
            content,
            file_name=filename,
            protocol=protocol,
            timeout=getattr(settings, "docreader_timeout", 1800.0),
            tls=getattr(settings, "docreader_tls", False),
            token=getattr(settings, "docreader_auth_token", ""),
            engine=chosen_engine,
        )

    sha256 = hashlib.sha256(content).hexdigest()
    ext = Path(filename).suffix.lower()
    if ext in {".txt", ".md", ".markdown"}:
        return _parse_text(content, sha256)
    if ext == ".pdf":
        return _parse_pdf_local(content, sha256)
    if ext == ".docx":
        return _parse_docx_local(content, sha256)
    if ext in {".xlsx", ".xlsm"}:
        return _parse_xlsx_local(content, sha256)
    if ext in {".html", ".htm"}:
        return _parse_html_local(content, sha256)
    if ext in _IMAGE_MIME_BY_EXT:
        return _parse_image_local(content, filename=filename, ext=ext, sha256=sha256)
    raise UnsupportedFormatError(f"unsupported file extension: {ext or '<none>'}")
