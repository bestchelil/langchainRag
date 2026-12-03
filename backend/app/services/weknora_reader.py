"""WeKnora DocReader response boundary; no storage, chunking or model calls.

Field contract follows docreader/proto/docreader.proto in Tencent/WeKnora.
Transport is injected so this module does not import the upstream parser's heavy
runtime or generated protobuf modules into the API process.
"""

import json
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Protocol


class ParseResponseError(ValueError):
    """An incomplete or invalid parse must never be published as successful."""


@dataclass(frozen=True)
class SourceSpan:
    start: int
    end: int
    locator_json: str


@dataclass(frozen=True)
class ParsedImage:
    filename: str
    original_ref: str
    mime_type: str
    storage_key: str
    data: bytes


@dataclass(frozen=True)
class ParsedDocument:
    markdown: str
    metadata: dict[str, str]
    sources: tuple[SourceSpan, ...]
    images: tuple[ParsedImage, ...]
    source_sha256: str | None = None


class StreamFrame(Protocol):
    """The minimal interface of generated ReadStreamResponse messages."""

    meta: Any
    image: Any

    def WhichOneof(self, name: str) -> str | None: ...


def decode_read_stream(
    frames: Iterable[StreamFrame], *, max_image_count: int = 1000,
    max_image_bytes: int = 128 * 1024 * 1024, max_markdown_bytes: int = 10 * 1024 * 1024,
    max_source_blocks: int = 100000, max_locator_bytes: int = 4096,
    max_metadata_bytes: int = 1024 * 1024, max_image_ref_bytes: int = 8192,
) -> ParsedDocument:
    """Consume one metadata header followed by images; offsets are code points.

    Transport exceptions intentionally propagate. A partial stream cannot yield a
    successful result. Locators remain in their native schema/normalized units;
    converting them to legacy point coordinates belongs to a separate adapter.
    """
    if min(max_image_count, max_image_bytes, max_markdown_bytes,
           max_source_blocks, max_locator_bytes, max_metadata_bytes, max_image_ref_bytes) <= 0:
        raise ValueError("response limits must be positive")
    header = None
    image_bytes = 0
    images: list[ParsedImage] = []
    sources: list[SourceSpan] = []
    for frame in frames:
        kind = frame.WhichOneof("payload")
        if kind == "meta":
            if header is not None:
                raise ParseResponseError("duplicate metadata frame")
            header = frame.meta
            if header.error:
                # Do not leak upstream error bodies (which may contain URLs/keys).
                raise ParseResponseError("docreader reported a parse error")
            if len(header.markdown_content.encode("utf-8")) > max_markdown_bytes:
                raise ParseResponseError("markdown exceeds response limit")
            metadata_size = sum(len(k.encode("utf-8")) + len(v.encode("utf-8"))
                                for k, v in header.metadata.items())
            if metadata_size > max_metadata_bytes:
                raise ParseResponseError("metadata exceeds response limit")
            if len(header.source_blocks) > max_source_blocks:
                raise ParseResponseError("source block count exceeds response limit")
            for block in header.source_blocks:
                if len(block.locator_json.encode("utf-8")) > max_locator_bytes:
                    raise ParseResponseError("source locator exceeds response limit")
                if not 0 <= block.start < block.end <= len(header.markdown_content):
                    raise ParseResponseError("source span outside markdown code point range")
                try:
                    locator = json.loads(block.locator_json)
                except (ValueError, TypeError) as exc:
                    raise ParseResponseError("invalid source locator JSON") from exc
                if not isinstance(locator, dict) or not locator.get("type"):
                    raise ParseResponseError("source locator must be a typed object")
                sources.append(SourceSpan(block.start, block.end, block.locator_json))
        elif kind == "image":
            if header is None:
                raise ParseResponseError("image received before metadata")
            image = frame.image
            if not image.image_data and not image.storage_key:
                raise ParseResponseError("image has no bytes or storage reference")
            ref_size = sum(len(value.encode("utf-8")) for value in (
                image.filename, image.original_ref, image.mime_type, image.storage_key,
            ))
            if ref_size > max_image_ref_bytes:
                raise ParseResponseError("image reference exceeds response limit")
            image_bytes += len(image.image_data)
            if len(images) >= max_image_count or image_bytes > max_image_bytes:
                raise ParseResponseError("image response limit exceeded")
            images.append(ParsedImage(
                image.filename, image.original_ref, image.mime_type,
                image.storage_key, bytes(image.image_data),
            ))
        else:
            raise ParseResponseError("empty or unknown stream frame")
    if header is None:
        raise ParseResponseError("missing metadata frame")
    # image_count is best-effort in the upstream protocol, not an exact count.
    if not header.markdown_content.strip() and not images:
        raise ParseResponseError("empty parse result")
    return ParsedDocument(
        header.markdown_content, dict(header.metadata), tuple(sources), tuple(images),
    )
