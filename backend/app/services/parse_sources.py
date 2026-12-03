"""Code-point source mapping for raw, unmodified parser Markdown.

Do not apply this mapper to normalized/re-written content. Such transformations
must supply a separate edit map rather than silently reuse stale offsets.
"""

import json
from dataclasses import dataclass

from backend.app.services.weknora_reader import ParsedDocument


@dataclass(frozen=True)
class SourceSlice:
    start: int
    end: int
    text: str
    locators: tuple[dict, ...]


def locate_slice(parsed: ParsedDocument, start: int, end: int) -> SourceSlice:
    """Return original text and all source locators intersecting [start, end)."""
    if not 0 <= start < end <= len(parsed.markdown):
        raise ValueError("slice outside raw markdown code point range")
    locators = []
    seen = set()
    for span in parsed.sources:
        if span.start < end and start < span.end:
            locator = json.loads(span.locator_json)
            key = json.dumps(locator, sort_keys=True, ensure_ascii=False)
            if key not in seen:
                seen.add(key)
                locators.append(locator)
    return SourceSlice(start, end, parsed.markdown[start:end], tuple(locators))


def image_reference_map(parsed: ParsedDocument) -> dict[str, int]:
    """Map exact upstream image references to image indices, rejecting ambiguity.

    No basenames, URL decoding or substring replacements: those collapse distinct
    resources. Missing/remote references are not fetched by this function.
    """
    result: dict[str, int] = {}
    for index, image in enumerate(parsed.images):
        ref = image.original_ref
        if not ref:
            continue
        if ref in result:
            previous = parsed.images[result[ref]]
            if (previous.data, previous.storage_key, previous.mime_type) != (
                image.data, image.storage_key, image.mime_type,
            ):
                raise ValueError("ambiguous image reference")
            continue
        result[ref] = index
    return result
