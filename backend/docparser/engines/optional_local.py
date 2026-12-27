"""可选扩展本地解析引擎：MarkItDown 与 OpenDataLoader（参考 WeKnora docreader/parser）。"""

from __future__ import annotations

import importlib.util
import io
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from backend.docparser.config import ParserConfig
from backend.docparser.exceptions import InvalidDocumentError, UnsupportedFormatError
from backend.docparser.models import ParsedBlock, ParsedDocument, SourceSpan
from backend.docparser.normalizer import normalize_html_tables
from backend.docparser.validator import ValidatedInput


def markitdown_available() -> tuple[bool, str]:
    if importlib.util.find_spec("markitdown") is None:
        return False, "未安装 markitdown Python 库（pip install markitdown）"
    return True, ""


def opendataloader_available() -> tuple[bool, str]:
    if importlib.util.find_spec("opendataloader_pdf") is None:
        return False, "未安装 opendataloader-pdf"
    java_bin = shutil.which("java")
    if not java_bin:
        return False, "未检测到 Java 11+ 运行环境"
    try:
        proc = subprocess.run(
            [java_bin, "-version"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if proc.returncode != 0:
            return False, "Java 运行环境不可用"
    except Exception:
        return False, "Java 版本检测失败"
    return True, ""


class MarkItDownEngine:
    """微软 MarkItDown 解析引擎（参考 WeKnora markitdown_parser.py）。"""

    def parse(self, item: ValidatedInput, config: ParserConfig) -> ParsedDocument:
        _ = config
        ok, reason = markitdown_available()
        if not ok:
            raise UnsupportedFormatError(reason)
        from markitdown import MarkItDown  # type: ignore[import-not-found]

        converter = MarkItDown()
        ext = item.resolved_ext()
        try:
            res = converter.convert_stream(io.BytesIO(item.content), file_extension=ext)
        except Exception as exc:
            raise InvalidDocumentError(f"MarkItDown 解析失败: {exc}") from exc

        markdown = normalize_html_tables(str(getattr(res, "text_content", "") or "").strip())
        if not markdown:
            raise InvalidDocumentError("MarkItDown 未提取到有效内容")
        span = SourceSpan(0, len(markdown), json.dumps({"type": ext.lstrip("."), "page": 1}))
        return ParsedDocument(
            markdown=markdown,
            metadata={"engine": "markitdown"},
            sources=(span,),
            images=(),
            blocks=(
                ParsedBlock(
                    block_type="text",
                    content=markdown,
                    page=1,
                    start=0,
                    end=len(markdown),
                ),
            ),
            source_sha256=item.sha256,
        )


class OpenDataLoaderEngine:
    """OpenDataLoader PDF 版面解析引擎（参考 WeKnora opendataloader_parser.py）。"""

    def parse(self, item: ValidatedInput, config: ParserConfig) -> ParsedDocument:
        _ = config
        if item.resolved_ext() != ".pdf":
            raise UnsupportedFormatError("OpenDataLoader 仅支持 PDF 文件")
        ok, reason = opendataloader_available()
        if not ok:
            raise UnsupportedFormatError(reason)
        import opendataloader_pdf  # type: ignore[import-not-found]

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            pdf_file = tmp_path / "input.pdf"
            out_dir = tmp_path / "out"
            out_dir.mkdir(parents=True, exist_ok=True)
            pdf_file.write_bytes(item.content)
            opendataloader_pdf.convert(
                input_path=str(pdf_file),
                output_dir=str(out_dir),
                format="markdown",
                quiet=True,
            )
            md_files = sorted(out_dir.glob("*.md"))
            if not md_files:
                raise InvalidDocumentError("OpenDataLoader 未生成 Markdown 输出")
            markdown = normalize_html_tables(md_files[0].read_text(encoding="utf-8").strip())

        if not markdown:
            raise InvalidDocumentError("OpenDataLoader 未提取到有效内容")
        span = SourceSpan(0, len(markdown), json.dumps({"type": "pdf", "page": 1}))
        return ParsedDocument(
            markdown=markdown,
            metadata={"engine": "opendataloader"},
            sources=(span,),
            images=(),
            source_sha256=item.sha256,
        )
