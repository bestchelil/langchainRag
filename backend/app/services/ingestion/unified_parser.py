"""Unified parser: dispatches to WeKnora docreader gRPC or local Python fallbacks."""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path

from backend.app.config import Settings
from backend.app.services import weknora_grpc
from backend.app.services.weknora_reader import ParsedDocument, SourceSpan


class UnsupportedFormatError(ValueError):
    """File extension or payload cannot be parsed by any configured engine."""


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
            page_text = doc[page_idx].get_text("text").strip()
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
        import openpyxl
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


def parse_document_bytes(
    content: bytes,
    *,
    filename: str,
    settings: Settings,
) -> ParsedDocument:
    """Parse raw document bytes via WeKnora docreader gRPC or local Python fallback."""
    if not content:
        raise UnsupportedFormatError("empty document bytes")

    if settings.docreader_address.strip() and settings.docreader_proto_dir.strip():
        protocol = weknora_grpc.load_protocol(Path(settings.docreader_proto_dir))
        return weknora_grpc.parse_bytes(
            settings.docreader_address,
            content,
            file_name=filename,
            protocol=protocol,
            timeout=settings.docreader_timeout,
            tls=settings.docreader_tls,
            token=settings.docreader_auth_token,
            engine=settings.docreader_engine,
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
    raise UnsupportedFormatError(f"unsupported file extension: {ext or '<none>'}")
