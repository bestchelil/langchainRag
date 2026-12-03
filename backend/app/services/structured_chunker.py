"""Chunk canonical blocks without normalizing their text or widening child citations."""

import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from hashlib import sha256

from backend.app.services.chunker import ChildChunk, ParentChunk

_MAX_CHILD_BYTES = 65_535
_MAX_CONTEXT_CHARS = 256
_CAPTION_KINDS = frozenset({"image", "heading", "figure", "caption"})
_SENTENCE_OR_ITEM_END = re.compile(r"(?:[。！？；!?;]+|\.(?=\s|$))[ \t]*|\r\n|[\r\n]")
_Span = tuple[int, int]
_Box = tuple[float, float, float, float]


def _anchor(key: str) -> str:
    """Keep legacy storage in varchar(100); source_metadata retains the full key."""
    if len(key) <= 100:
        return key
    return f"{key[:35]}:{sha256(key.encode('utf-8')).hexdigest()}"


@dataclass(frozen=True)
class Locator:
    """A source region; offsets are relative to the canonical block, end exclusive."""

    page: int
    bbox: tuple[float, float, float, float] | None = None
    start: int | None = None
    end: int | None = None


@dataclass(frozen=True)
class StructuredBlock:
    key: str
    kind: str
    text: str
    title_path: tuple[str, ...]
    sources: tuple[Locator, ...]
    metadata: dict = field(default_factory=dict)
    units: tuple[tuple[int, int], ...] = ()
    repeat_context: str = ""


@dataclass(frozen=True)
class _Budget:
    limit: int
    count_tokens: Callable[[str], int] | None

    def within(self, content: str) -> bool:
        nbytes = len(content.encode("utf-8"))
        if nbytes > _MAX_CHILD_BYTES:
            return False
        count = self.count_tokens(content) if self.count_tokens is not None else nbytes
        return count <= self.limit

    def count(self, content: str) -> int:
        if self.count_tokens is None:
            return len(content.encode("utf-8"))
        return self.count_tokens(content)

    @property
    def mode(self) -> str:
        return "estimated_utf8_bytes" if self.count_tokens is None else "injected"


def _validate(block: StructuredBlock) -> None:
    last = 0
    for start, end in block.units:
        if not last <= start < end <= len(block.text):
            raise ValueError(f"{block.key!r}: expected ordered, non-overlapping atomic ranges")
        last = end
    for source in block.sources:
        start, end = source.start, source.end
        if (
            (start is not None and not 0 <= start <= len(block.text))
            or (end is not None and not 0 <= end <= len(block.text))
            or (start is not None and end is not None and start > end)
        ):
            raise ValueError(f"{block.key!r}: source offsets out of range or reversed")


def _source_fields(sources: tuple[Locator, ...]) -> tuple[int | None, _Box | None]:
    # A legacy single bbox cannot represent an aggregate of regions/pages.
    if not sources:
        return None, None
    return sources[0].page, sources[0].bbox if len(sources) == 1 else None


def _intersecting(block: StructuredBlock, span: _Span) -> tuple[Locator, ...]:
    start, end = span
    if span == (0, len(block.text)):
        # A whole-block citation also identifies block-level (unranged) sources.
        return block.sources
    return tuple(
        source
        for source in block.sources
        if source.start is not None
        and source.end is not None
        and max(start, source.start) < min(end, source.end)
    )


def _pages(sources: tuple[Locator, ...]) -> list[int]:
    return sorted({source.page for source in sources})


def _locations(sources: tuple[Locator, ...]) -> list[dict]:
    return [
        {
            "page": source.page,
            "bbox": list(source.bbox) if source.bbox is not None else None,
            "start": source.start,
            "end": source.end,
        }
        for source in sources
    ]


def _metadata(
    block: StructuredBlock,
    sources: tuple[Locator, ...],
    span: _Span,
    strategy: str,
    budget: _Budget,
) -> dict:
    return {
        "key": block.key,
        "title_path": list(block.title_path),
        "pages": _pages(sources),
        "source_locations": _locations(sources),
        "strategy": strategy,
        "char_span": list(span),
        "token_count_mode": budget.mode,
    }


def _cover_units(block: StructuredBlock) -> Iterator[_Span]:
    """Attach leading/trailing separators or headers without cutting an atomic unit."""
    start = 0
    for i in range(len(block.units)):
        end = block.units[i + 1][0] if i + 1 < len(block.units) else len(block.text)
        yield start, end
        start = end


def _safe_code_units(block: StructuredBlock) -> bool:
    """Only explicit units qualify; non-whitespace outside them may be syntax."""
    if len(block.units) < 2:
        return False
    last = 0
    for start, end in block.units:
        if block.text[last:start].strip():
            return False
        last = end
    return not block.text[last:].strip()


def _text_units(text: str) -> Iterator[_Span]:
    start = 0
    for boundary in _SENTENCE_OR_ITEM_END.finditer(text):
        end = boundary.end()
        yield start, end
        start = end
    if start < len(text):
        yield start, len(text)


def _line_units(text: str) -> Iterator[_Span]:
    start = 0
    for line in text.splitlines(keepends=True):
        end = start + len(line)
        yield start, end
        start = end


def _fits(text: str, start: int, end: int, budget: _Budget) -> bool:
    # Even one byte per character would exceed the limit; avoid large trial slices.
    return end - start <= _MAX_CHILD_BYTES and budget.within(text[start:end])


def _pack(
    text: str, units: Iterable[_Span], budget: _Budget, header: str = ""
) -> Iterator[tuple[_Span, bool]]:
    """Group adjacent units; reserve space for a header where it fits a single row."""
    start = end = 0
    contextual = False
    for unit_start, unit_end in units:
        if end > start:
            if _fits(text, start, unit_end, budget) and (
                not contextual or budget.within(_join(header, text[start:unit_end]))
            ):
                end = unit_end
                continue
            yield (start, end), True
        if _fits(text, unit_start, unit_end, budget):
            start, end = unit_start, unit_end
            row = text[start:end]
            contextual = (
                bool(header)
                and not _starts_context(row, header)
                and budget.within(_join(header, row))
            )
        else:
            yield (unit_start, unit_end), False
            start = end = unit_end
    if end > start:
        yield (start, end), True


def _prefix_end(text: str, start: int, end: int, budget: _Budget) -> int:
    """Find a bounded fitting prefix; injected token counts need not be monotonic."""
    if not _fits(text, start, start + 1, budget):
        return start
    # Geometric growth keeps repeated probes bounded for a very long unbroken line.
    fitting = start + 1
    size = 2
    while fitting < end:
        probe = min(start + size, end)
        if not _fits(text, start, probe, budget):
            upper = probe - 1
            while fitting < upper:
                mid = (fitting + upper + 1) // 2
                if _fits(text, start, mid, budget):
                    fitting = mid
                else:
                    upper = mid - 1
            break
        fitting = probe
        size *= 2
    return fitting


def _split_prose(text: str, span: _Span, budget: _Budget) -> Iterator[tuple[_Span, str]]:
    start, limit = span
    while start < limit:
        end = _prefix_end(text, start, limit, budget)
        if end == start:
            # An individual code point can exceed tiny budgets (e.g. one UTF-8 byte).
            yield (start, start + 1), "text_reference"
            start += 1
            continue
        if end < limit:
            # Prefer a word break in the latter half of a bounded fallback span.
            for i in range(end, (start + end) // 2, -1):
                if text[i - 1].isspace() and _fits(text, start, i, budget):
                    end = i
                    break
        yield (start, end), "text_bounded"
        start = end


def _spans(block: StructuredBlock, budget: _Budget) -> Iterator[tuple[_Span, str]]:
    text = block.text
    whole = (0, len(text))
    if not text:
        yield whole, f"{block.kind}_caption"
        return
    if block.kind == "code":
        if _fits(text, *whole, budget):
            yield whole, "code_whole"
            return
        if not _safe_code_units(block):
            yield whole, "code_reference"
            return
        units = _cover_units(block)
        strategy, fallback = "code_units", "code_reference"
    elif block.kind == "table":
        units = _cover_units(block) if block.units else _line_units(text)
        strategy, fallback = "table_rows", "table_row_reference"
    else:
        units = _cover_units(block) if block.units else _text_units(text)
        is_caption = block.kind in _CAPTION_KINDS or block.metadata.get("role") == "heading"
        strategy = f"{block.kind}_caption" if is_caption else "text_sentences"
        fallback = f"{block.kind}_reference" if block.units else None

    header = block.repeat_context if block.kind == "table" else ""
    if len(header) > _MAX_CONTEXT_CHARS or not header.strip():
        header = ""
    for span, fits in _pack(text, units, budget, header):
        if fits:
            yield span, strategy
        elif fallback:
            yield span, fallback
        else:
            yield from _split_prose(text, span, budget)


def _join(prefix: str, content: str) -> str:
    if not prefix or not content:
        return prefix + content
    return prefix + ("" if prefix.endswith(("\n", "\r")) else "\n") + content


def _starts_context(content: str, context: str) -> bool:
    return content.lstrip().startswith(context.strip())


def _caption(block: StructuredBlock) -> str:
    caption = block.metadata.get("caption")
    return caption if isinstance(caption, str) else ""


def _reference(block: StructuredBlock, span: _Span, budget: _Budget) -> str:
    caption = block.repeat_context or _caption(block) or " / ".join(block.title_path)
    location = f"{block.key} [{span[0]}:{span[1]}]"
    label = f"{block.kind.capitalize()} reference: {location}"
    for candidate in (
        _join(caption[:_MAX_CONTEXT_CHARS], label),
        label,
        _join(caption[:_MAX_CONTEXT_CHARS], block.key),
        block.key,
        caption,
        block.kind,
        "?",
    ):
        candidate = candidate[:_MAX_CONTEXT_CHARS]
        if candidate.strip() and budget.within(candidate):
            return candidate
    return ""


def _retrieval_view(
    block: StructuredBlock,
    span: _Span,
    strategy: str,
    previous: _Span | None,
    overlap: int,
    budget: _Budget,
) -> tuple[str, _Span | None]:
    if strategy.endswith("_reference"):
        return _reference(block, span, budget), None

    start, end = span
    content = block.text[start:end]
    caption = _caption(block)
    repeated = block.repeat_context or caption
    title = " / ".join(block.title_path)
    placeholder = block.kind in {"image", "figure"} and content.strip() == "[Image]"
    if not content.strip() or (placeholder and repeated.strip()):
        searchable = (repeated.strip() or title.strip())[:_MAX_CONTEXT_CHARS]
        if searchable:
            bounded = searchable[: _prefix_end(searchable, 0, len(searchable), budget)]
            if bounded.strip():
                return bounded, None
        if not content and block.kind in _CAPTION_KINDS:
            return _reference(block, span, budget), None
        return content, None

    # Structural payload is primary. Repeat complete bounded context only if it fits
    # beside that payload, and avoid duplicating a header already in the canonical slice.
    prefix = ""
    if (
        repeated.strip()
        and len(repeated) <= _MAX_CONTEXT_CHARS
        and not _starts_context(content, repeated)
        and budget.within(_join(repeated, content))
    ):
        prefix = repeated
    if (
        title.strip()
        and len(title) <= _MAX_CONTEXT_CHARS
        and not content.lstrip().startswith(title)
    ):
        candidate = _join(title, prefix)
        if budget.within(_join(candidate, content)):
            prefix = candidate

    overlap_span = None
    if (
        overlap
        and previous is not None
        and previous[1] == start
        and block.kind not in _CAPTION_KINDS | {"code", "table"}
        and block.metadata.get("role") != "heading"
        and not block.units
    ):
        # Bounded context, not part of this child's canonical span or source list.
        lower = max(previous[0], start - min(overlap, _MAX_CONTEXT_CHARS))
        for tail_start in range(lower, start):
            tail = block.text[tail_start:start]
            if tail.strip() and budget.within(_join(prefix, _join(tail, content))):
                content = _join(tail, content)
                overlap_span = tail_start, start
                break
    return _join(prefix, content), overlap_span


def chunk_structured(
    blocks: Iterable[StructuredBlock],
    *,
    child_budget: int = 512,
    overlap: int = 0,
    count_tokens: Callable[[str], int] | None = None,
) -> list[ParentChunk]:
    """Build one verbatim parent per input block and globally sequenced retrieval children.

    The default token estimate counts UTF-8 bytes (deliberately conservative, not
    model-tokenizer output). An injected counter is applied to the whole retrieval
    view; the 65,535-byte child ceiling remains independent. ``overlap`` is optional
    prose context in canonical characters, up to 256; it never widens a citation.
    Unranged sources identify the whole block, not a particular split child.
    """
    if child_budget <= 0 or overlap < 0:
        raise ValueError("child_budget must be positive and overlap non-negative")
    budget = _Budget(child_budget, count_tokens)
    parents = []
    child_seq = 0
    for parent_seq, block in enumerate(blocks):
        _validate(block)
        anchor_id = _anchor(block.key)
        parent_meta = _metadata(block, block.sources, (0, len(block.text)), "canonical", budget)
        parent_meta["metadata"] = dict(block.metadata)
        children = []
        previous = None
        for span, strategy in _spans(block, budget):
            content, overlap_span = _retrieval_view(
                block, span, strategy, previous, overlap, budget
            )
            previous = None if strategy.endswith("_reference") else span
            if not content:
                continue
            sources = _intersecting(block, span)
            page, bbox = _source_fields(sources)
            child_meta = _metadata(block, sources, span, strategy, budget)
            child_meta["parent_pages"] = _pages(block.sources)
            if overlap_span is not None:
                overlap_sources = _intersecting(block, overlap_span)
                child_meta["overlap_char_span"] = list(overlap_span)
                child_meta["overlap_source_locations"] = _locations(overlap_sources)
            children.append(
                ChildChunk(
                    seq=child_seq,
                    parent_seq=parent_seq,
                    content=content,
                    token_count=budget.count(content),
                    block_type=block.kind,
                    page=page,
                    bbox=bbox,
                    anchor_id=anchor_id,
                    source_metadata=child_meta,
                )
            )
            child_seq += 1
        page, bbox = _source_fields(block.sources)
        parents.append(
            ParentChunk(
                seq=parent_seq,
                content=block.text,
                token_count=budget.count(block.text),
                children=tuple(children),
                block_type=block.kind,
                page=page,
                bbox=bbox,
                anchor_id=anchor_id,
                source_metadata=parent_meta,
            )
        )
    return parents
