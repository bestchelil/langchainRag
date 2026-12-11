"""Unified multimodal document ingestion package."""

from backend.app.services.ingestion.pipeline import (
    IngestPipelineResult,
    build_parser_config,
    ingest_kb_document,
    parse_and_chunk_staged_source,
    rewrite_images_and_remap_spans,
    stage_kb_source,
)
from backend.docparser import UnsupportedFormatError

__all__ = [
    "IngestPipelineResult",
    "UnsupportedFormatError",
    "build_parser_config",
    "ingest_kb_document",
    "parse_and_chunk_staged_source",
    "rewrite_images_and_remap_spans",
    "stage_kb_source",
]
