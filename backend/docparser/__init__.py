"""独立、无业务耦合的文档解析组件。"""

from backend.docparser.config import EngineType, ParserConfig
from backend.docparser.exceptions import (
    DocParserError,
    DocumentTooLargeError,
    InvalidDocumentError,
    RemoteParserError,
    UnsupportedFormatError,
)
from backend.docparser.facade import parse_document, parse_file
from backend.docparser.models import ParsedBlock, ParsedDocument, ParsedImage, SourceSpan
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
    "RemoteParserError",
    "SourceSpan",
    "UnsupportedFormatError",
    "parse_document",
    "parse_file",
]
