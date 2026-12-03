"""Offline regression tests for opt-in PDF block grouping; no ingestion or services."""

from dataclasses import replace

import pytest

from backend.app.services.chunker import chunk_blocks
from backend.app.services.extractor import Block
from backend.app.services.layout_grouping import group_blocks


def text_block(text="fragment", bbox=(72.0, 100.0, 300.0, 112.0), **metadata):
    return Block(page=1, bbox=bbox, block_type="text", text=text, **metadata)


def following(text="continuation", **metadata):
    return text_block(text, bbox=(72.0, 116.0, 280.0, 128.0), **metadata)


def test_default_is_opt_in_and_returns_separate_list():
    blocks = [text_block(), following()]
    result = group_blocks(blocks)
    assert result == blocks
    assert result is not blocks
    assert all(actual is original for actual, original in zip(result, blocks, strict=True))


@pytest.mark.parametrize(
    "fragments",
    [
        ["@Transactional", "public void save(Order order) {", "    repository.save(order);"],
        ["注：申请材料应包含", "有效身份证明及相关附件。", "补充材料可后续提交。"],
    ],
)
def test_annotation_and_function_fragments_merge_with_verbatim_text(fragments):
    blocks = [
        text_block(fragment, bbox=(72.0, 100.0 + 16 * i, 300.0, 112.0 + 16 * i))
        for i, fragment in enumerate(fragments)
    ]
    original = list(blocks)
    result = group_blocks(blocks, enabled=True)
    assert len(result) == 1
    assert result[0].text == "\n".join(fragments)
    assert result[0].bbox == (72.0, 100.0, 300.0, 144.0)
    assert blocks == original
    assert result[0] is not blocks[0]


def test_union_bbox_and_metadata_survive_chunking():
    first = text_block("@Override", anchor_id="function-1")
    second = text_block(
        "  public String name() {}\n",
        bbox=(80.0, 116.0, 320.0, 130.0),
        anchor_id="function-1",
    )
    grouped = group_blocks([first, second], enabled=True)
    merged = grouped[0]
    assert merged == Block(
        page=1,
        bbox=(72.0, 100.0, 320.0, 130.0),
        block_type="text",
        text="@Override\n  public String name() {}\n",
        anchor_id="function-1",
    )
    parents = chunk_blocks(grouped)
    assert len(parents) == 1
    for source in [parents[0], *parents[0].children]:
        assert (source.page, source.bbox, source.block_type, source.anchor_id) == (
            merged.page,
            merged.bbox,
            merged.block_type,
            merged.anchor_id,
        )


@pytest.mark.parametrize(
    "second",
    [
        replace(following(), page=2),
        replace(following(), page=None),
        replace(following(), page=0),
        replace(following(), block_type="image"),
        replace(following(), block_type="table"),
        replace(following(), block_type="code"),
        replace(following(), anchor_id="different-anchor"),
        replace(following(), bbox=None),
        replace(following(), bbox=(330.0, 116.0, 500.0, 128.0)),
        replace(following(), bbox=(250.0, 116.0, 500.0, 128.0)),
        replace(following(), bbox=(72.0, 125.0, 280.0, 137.0)),
        replace(following(), bbox=(72.0, 90.0, 280.0, 102.0)),
        replace(following(), bbox=(72.0, 108.0, 280.0, 120.0)),
        replace(following(), bbox=(100.0, 116.0, 300.0, 128.0)),
    ],
)
def test_page_column_type_anchor_gap_and_geometry_boundaries(second):
    blocks = [text_block(), second]
    assert group_blocks(blocks, enabled=True) == blocks


@pytest.mark.parametrize("anchor_pair", [(None, "a"), ("a", None), ("a", "b")])
def test_incompatible_anchors_never_discard_metadata(anchor_pair):
    blocks = [text_block(anchor_id=anchor_pair[0]), following(anchor_id=anchor_pair[1])]
    assert group_blocks(blocks, enabled=True) == blocks


@pytest.mark.parametrize(
    "bbox",
    [
        None,
        (72.0, 100.0, 72.0, 112.0),
        (300.0, 100.0, 72.0, 112.0),
        (72.0, 112.0, 300.0, 100.0),
        (72.0, 100.0, float("inf"), 112.0),
        (float("nan"), 100.0, 300.0, 112.0),
    ],
)
def test_invalid_geometry_is_preserved_as_a_boundary(bbox):
    blocks = [text_block(bbox=bbox), following()]
    result = group_blocks(blocks, enabled=True)
    assert len(result) == 2
    assert result[0] is blocks[0]
    assert result[1] is blocks[1]


@pytest.mark.parametrize("boundary", [Block(1, None, "image", ""), text_block(" \n ")])
def test_empty_image_or_blank_text_prevents_merging_across_it(boundary):
    blocks = [text_block(), boundary, following()]
    result = group_blocks(blocks, enabled=True)
    assert result == blocks
    assert result[1] is boundary


def test_size_includes_added_separator_and_does_not_split_oversized_input():
    blocks = [text_block("abc"), following("def")]
    assert group_blocks(blocks, enabled=True, max_chars=6) == blocks
    assert group_blocks(blocks, enabled=True, max_chars=7)[0].text == "abc\ndef"
    oversized = text_block("x" * 2000)
    assert group_blocks([oversized, following()], enabled=True, max_chars=10) == [
        oversized,
        following(),
    ]


def test_vertical_gap_boundary_and_threshold_configuration():
    blocks = [text_block(), replace(following(), bbox=(72.0, 124.0, 280.0, 136.0))]
    assert len(group_blocks(blocks, enabled=True)) == 1  # Exactly 12pt.
    assert group_blocks(blocks, enabled=True, max_vertical_gap=11.9) == blocks
    touching = [text_block(), replace(following(), bbox=(72.0, 112.0, 280.0, 124.0))]
    assert len(group_blocks(touching, enabled=True, max_vertical_gap=0)) == 1


def test_overlap_threshold_is_inclusive_and_uses_narrower_width():
    blocks = [
        text_block(bbox=(0.0, 0.0, 100.0, 10.0)),
        text_block("b", bbox=(20.0, 12.0, 120.0, 22.0)),
    ]
    assert len(group_blocks(blocks, enabled=True, min_column_overlap=0.8)) == 1
    assert group_blocks(blocks, enabled=True, min_column_overlap=0.81) == blocks


def test_common_corridor_prevents_column_drift_even_when_pairs_overlap():
    blocks = [
        text_block(str(i), bbox=(20.0 * i, 20.0 * i, 100.0 + 20 * i, 10.0 + 20 * i))
        for i in range(5)
    ]
    result = group_blocks(blocks, enabled=True, max_left_shift=100)
    # Each adjacent pair has 80% overlap; a third member has only 75%
    # overlap with the remaining common corridor of the preceding pair.
    assert [block.text for block in result] == ["0\n1", "2\n3", "4"]


def test_order_headers_and_all_text_are_preserved_without_sorting_or_filtering():
    blocks = [
        text_block("Official header", bbox=(72.0, 0.0, 300.0, 12.0)),
        text_block("  First paragraph\n", bbox=(72.0, 100.0, 300.0, 112.0)),
        following("Second paragraph"),
        replace(text_block("Page two header"), page=2),
        text_block("Earlier page encountered later", bbox=(72.0, 500.0, 300.0, 512.0)),
    ]
    result = group_blocks(blocks, enabled=True)
    assert [b.text for b in result] == [
        "Official header",
        "  First paragraph\n\nSecond paragraph",
        "Page two header",
        "Earlier page encountered later",
    ]
    assert [b.page for b in result] == [1, 1, 2, 1]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_chars": 0},
        {"max_chars": 1.5},
        {"max_chars": True},
        {"max_vertical_gap": -1},
        {"max_vertical_gap": float("nan")},
        {"min_column_overlap": 0},
        {"min_column_overlap": 1.1},
        {"min_column_overlap": float("inf")},
        {"max_left_shift": -1},
        {"max_left_shift": float("inf")},
    ],
)
def test_invalid_enabled_parameters_fail_explicitly(kwargs):
    with pytest.raises(ValueError):
        group_blocks([], enabled=True, **kwargs)


def test_empty_input_and_repeated_calls_are_deterministic():
    assert group_blocks([], enabled=True) == []
    blocks = [text_block(), following()]
    assert group_blocks(blocks, enabled=True) == group_blocks(blocks, enabled=True)
