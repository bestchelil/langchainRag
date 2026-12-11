"""docparser 统一对外入口：前置校验 + 远程/本地引擎路由 + 输出兜底校验。"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from backend.docparser.config import ParserConfig
from backend.docparser.engines.docreader_grpc import DocReaderGrpcEngine
from backend.docparser.engines.office_text import OfficeTextLocalEngine
from backend.docparser.engines.pdf_local import PdfLocalEngine
from backend.docparser.exceptions import InvalidDocumentError, RemoteParserError
from backend.docparser.models import ParsedDocument
from backend.docparser.validator import ValidatedInput, validate_and_sniff

_REMOTE_ENGINES = frozenset({"builtin", "opendataloader"})
_PDF_ENGINE = PdfLocalEngine()
_OFFICE_TEXT_ENGINE = OfficeTextLocalEngine()
_GRPC_ENGINE = DocReaderGrpcEngine()


def _parse_local(item: ValidatedInput, config: ParserConfig) -> ParsedDocument:
    if item.ext == ".pdf":
        return _PDF_ENGINE.parse(item, config)
    return _OFFICE_TEXT_ENGINE.parse(item, config)


def parse_document(
    content: bytes,
    *,
    filename: str,
    config: ParserConfig | None = None,
) -> ParsedDocument:
    """统一内存字节解析入口：安全嗅探 → 引擎路由 → 结果规范化。"""
    cfg = config or ParserConfig()
    item = validate_and_sniff(content, filename=filename, max_file_bytes=cfg.max_file_bytes)

    has_remote = bool(cfg.docreader_address.strip() and cfg.docreader_proto_dir.strip())
    use_remote = cfg.engine in _REMOTE_ENGINES or (cfg.engine == "auto" and has_remote)

    doc: ParsedDocument
    if use_remote:
        try:
            doc = _GRPC_ENGINE.parse(item, cfg)
        except RemoteParserError:
            if not cfg.allow_local_fallback:
                raise
            doc = _parse_local(item, cfg)
    else:
        doc = _parse_local(item, cfg)

    if not doc.markdown.strip() and not doc.images:
        raise InvalidDocumentError("文档解析结果为空")
    if doc.source_sha256 != item.sha256:
        doc = replace(doc, source_sha256=item.sha256)
    return doc


def parse_file(
    path: Path,
    *,
    config: ParserConfig | None = None,
) -> ParsedDocument:
    """本地文件解析入口：受限读取后委托 parse_document。"""
    cfg = config or ParserConfig()
    if not path.is_file():
        raise InvalidDocumentError(f"文件不存在: {path}")
    with path.open("rb") as fh:
        data = fh.read(cfg.max_file_bytes + 1)
    return parse_document(data, filename=path.name, config=cfg)
