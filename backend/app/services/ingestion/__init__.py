"""Unified multimodal document ingestion package."""

from backend.app.services.ingestion.pipeline import (
    IngestPipelineResult,
    build_parser_config,
    ingest_kb_document,
    rewrite_images_and_remap_spans,
)
from backend.docparser import UnsupportedFormatError, parse_document

__all__ = [
    "IngestPipelineResult",
    "UnsupportedFormatError",
    "build_parser_config",
    "ingest_kb_document",
    "parse_document",
    "rewrite_images_and_remap_spans",
]
