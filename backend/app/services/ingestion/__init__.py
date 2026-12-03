"""Unified multimodal document ingestion package."""

from backend.app.services.ingestion.pipeline import (
    IngestPipelineResult,
    ingest_kb_document,
    rewrite_images_and_remap_spans,
)
from backend.app.services.ingestion.unified_parser import (
    UnsupportedFormatError,
    parse_document_bytes,
)

__all__ = [
    "IngestPipelineResult",
    "UnsupportedFormatError",
    "ingest_kb_document",
    "parse_document_bytes",
    "rewrite_images_and_remap_spans",
]
