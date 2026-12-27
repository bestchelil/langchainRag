"""独立、无业务耦合的文档解析组件（参考 WeKnora 多引擎路由 + gRPC 流式架构）。"""

from backend.docparser.config import EngineType, ParserConfig, ParserEngineRule
from backend.docparser.exceptions import (
    DocParserError,
    DocumentTooLargeError,
    InvalidDocumentError,
    RemoteParserError,
    UnsupportedFormatError,
)
from backend.docparser.facade import list_engines, parse_document, parse_file
from backend.docparser.models import ParsedBlock, ParsedDocument, ParsedImage, SourceSpan
from backend.docparser.normalizer import normalize_html_tables
from backend.docparser.registry import ParserEngineInfo, ParserEngineRegistry, registry
from backend.docparser.validator import SUPPORTED_EXTENSIONS

__all__ = [
    "SUPPORTED_EXTENSIONS",
    "DocParserError",
    "DocumentTooLargeError",
    "EngineType",
    "InvalidDocumentError",
    "ParsedBlock",
    "ParsedDocument",
    "ParsedImage",
    "ParserConfig",
    "ParserEngineInfo",
    "ParserEngineRegistry",
    "ParserEngineRule",
    "RemoteParserError",
    "SourceSpan",
    "UnsupportedFormatError",
    "list_engines",
    "normalize_html_tables",
    "parse_document",
    "parse_file",
    "registry",
]
