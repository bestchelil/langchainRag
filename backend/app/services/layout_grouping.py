"""Opt-in, geometry-only grouping of consecutive PDF text blocks.

Conceptually inspired by constrained same-page/column merging in RAGFlow v0.22.0;
this implementation uses only the local extractor's Block model. It performs no
I/O, sorting, OCR, semantic classification, or header/footer removal.
"""

from dataclasses import replace
from math import isfinite

from backend.app.services.extractor import Block


def _eligible(block: Block) -> bool:
    bbox = block.bbox
    return (
        block.block_type == "text"
        and bool(block.text.strip())
        and block.page is not None
        and block.page >= 1
        and bbox is not None
        and all(isfinite(value) for value in bbox)
        and bbox[0] < bbox[2]
        and bbox[1] < bbox[3]
    )


def group_blocks(
    blocks: list[Block],
    *,
    enabled: bool = False,
    max_chars: int = 1200,
    max_vertical_gap: float = 12.0,
    min_column_overlap: float = 0.8,
    max_left_shift: float = 24.0,
) -> list[Block]:
    """Return blocks in input order, optionally joining adjacent text with ``\n``.

    Off by default; disabled calls return a shallow list copy. Enabled calls
    require valid positive-area finite bboxes and known positive page numbers.
    Only consecutive nonblank text with equal page and anchor_id may merge.
    Images, other types, blank text and missing/invalid geometry are retained
    unchanged and break grouping. No input list or Block is modified.

    Each next bbox must start at/below the preceding bbox's bottom, within
    max_vertical_gap points (inclusive). Its horizontal overlap with the
    intersection of *all* group members must cover min_column_overlap of the
    narrower interval, and its left edge must remain within max_left_shift
    points of the group's first left edge. This limits sideways chain drift;
    it does not infer actual columns or repair extractor reading order.

    Text is kept verbatim with one added newline per join; the newline counts
    toward max_chars. Oversized originals pass through without splitting.
    Merged metadata comes from dataclasses.replace on the first block, changing
    only text and bbox (the union of every member). Compatible anchors survive;
    different anchors, including None versus a value, cannot merge. The union
    gives group-level provenance, not precise per-fragment highlighting.

    These are geometric heuristics: nearby unrelated paragraphs or headers may
    still join, and indented, overlapping, or distant related fragments may not.
    """
    if not enabled:
        return list(blocks)
    if isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars < 1:
        raise ValueError("max_chars must be a positive integer")
    if not isfinite(max_vertical_gap) or max_vertical_gap < 0:
        raise ValueError("max_vertical_gap must be finite and nonnegative")
    if not isfinite(min_column_overlap) or not 0 < min_column_overlap <= 1:
        raise ValueError("min_column_overlap must be in (0, 1]")
    if not isfinite(max_left_shift) or max_left_shift < 0:
        raise ValueError("max_left_shift must be finite and nonnegative")

    result: list[Block] = []
    # Keep source geometry separately from the growing output union.
    previous: Block | None = None
    corridor: tuple[float, float] | None = None
    first_left = 0.0
    for block in blocks:
        if not _eligible(block):
            result.append(block)
            previous = None
            corridor = None
            continue

        bbox = block.bbox
        assert bbox is not None
        if previous is not None and corridor is not None:
            previous_bbox = previous.bbox
            assert previous_bbox is not None
            current = result[-1]
            gap = bbox[1] - previous_bbox[3]
            overlap = min(corridor[1], bbox[2]) - max(corridor[0], bbox[0])
            narrower_width = min(corridor[1] - corridor[0], bbox[2] - bbox[0])
            if (
                block.page == current.page
                and block.anchor_id == current.anchor_id
                and 0 <= gap <= max_vertical_gap
                and overlap >= min_column_overlap * narrower_width
                and abs(bbox[0] - first_left) <= max_left_shift
                and len(current.text) + 1 + len(block.text) <= max_chars
            ):
                current_bbox = current.bbox
                assert current_bbox is not None
                result[-1] = replace(
                    current,
                    text=current.text + "\n" + block.text,
                    bbox=(
                        min(current_bbox[0], bbox[0]),
                        min(current_bbox[1], bbox[1]),
                        max(current_bbox[2], bbox[2]),
                        max(current_bbox[3], bbox[3]),
                    ),
                )
                corridor = (max(corridor[0], bbox[0]), min(corridor[1], bbox[2]))
                previous = block
                continue

        result.append(block)
        previous = block
        corridor = (bbox[0], bbox[2])
        first_left = bbox[0]
    return result
