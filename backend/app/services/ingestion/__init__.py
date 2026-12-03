"""Unified multimodal document ingestion package."""

from backend.app.services.ingestion.unified_parser import (
    UnsupportedFormatError,
    parse_document_bytes,
)

__all__ = ["UnsupportedFormatError", "parse_document_bytes"]
