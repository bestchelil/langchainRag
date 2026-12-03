"""Structured chunking tests: no database, network, or tokenizer dependency."""

import json

import pytest

from backend.app.services.structured_chunker import Locator, StructuredBlock, chunk_structured


def test_canonical_spans_are_exact_and_overlap_does_not_change_child_sources():
    text = "甲乙。丙丁。戊己。"
    left_box = (1.0, 2.0, 3.0, 4.0)
    blocks = [
        StructuredBlock(
            "section-1",
            "text",
            text,
            (),
            (Locator(1, left_box, 0, 3), Locator(2, start=3, end=9), Locator(3)),
            metadata={"origin": "fixture"},
        ),
        StructuredBlock("heading-2", "heading", "标题", (), (Locator(4),)),
    ]
    parents = chunk_structured(blocks, child_budget=5, overlap=1, count_tokens=len)
    assert parents == chunk_structured(blocks, child_budget=5, overlap=1, count_tokens=len)
    parent, heading = parents
    assert parent.content == text
    assert parent.source_metadata["metadata"] == {"origin": "fixture"}
    assert parent.source_metadata["char_span"] == [0, len(text)]
    assert parent.source_metadata["pages"] == [1, 2, 3]
    assert [p.seq for p in parents] == [0, 1]
    assert [c.seq for p in parents for c in p.children] == [0, 1, 2, 3]
    assert heading.children[0].page == 4

    first, middle, last = parent.children
    assert [c.source_metadata["char_span"] for c in parent.children] == [[0, 3], [3, 6], [6, 9]]
    assert [c.source_metadata["pages"] for c in parent.children] == [[1], [2], [2]]
    assert [c.parent_seq for c in parent.children] == [parent.seq] * 3
    assert first.bbox == left_box
    assert middle.bbox is None
    assert middle.content == "。\n丙丁。"
    assert middle.source_metadata["overlap_char_span"] == [2, 3]
    assert middle.source_metadata["overlap_source_locations"][0]["page"] == 1
    assert middle.source_metadata["parent_pages"] == [1, 2, 3]
    assert last.source_metadata["key"] == "section-1"
    assert json.loads(json.dumps(parent.source_metadata))["source_locations"][0] == {
        "page": 1,
        "bbox": list(left_box),
        "start": 0,
        "end": 3,
    }


def test_default_estimate_counts_bytes_and_text_fallback_never_loses_characters():
    text = "😀界! " * 30
    block = StructuredBlock("prose", "text", text, (), ())
    (parent,) = chunk_structured([block], child_budget=7)
    child_spans = [c.source_metadata["char_span"] for c in parent.children]
    assert "".join(text[a:b] for a, b in child_spans) == text
    assert "".join(c.content for c in parent.children) == text
    assert all(c.token_count == len(c.content.encode("utf-8")) <= 7 for c in parent.children)
    assert parent.source_metadata["token_count_mode"] == "estimated_utf8_bytes"


def test_utf8_byte_limit_is_independent_of_injected_budget():
    text = "😀" * 17_000
    block = StructuredBlock("large-utf8", "text", text, (), ())
    (parent,) = chunk_structured([block], child_budget=len(text), count_tokens=len)
    assert parent.content == text
    assert "".join(c.content for c in parent.children) == text
    assert parent.children[0].source_metadata["token_count_mode"] == "injected"
    assert len(parent.children) == 2
    assert all(len(c.content.encode("utf-8")) <= 65535 for c in parent.children)
    assert all(c.token_count == len(c.content) for c in parent.children)


def test_table_preserves_explicit_multiline_rows_and_repeats_context():
    header = "H|V\n"
    row1 = "A|data\n wrapped cell\n"
    row2 = "B|data\n wrapped cell\n"
    text = header + row1 + row2
    boundary = len(header + row1)
    table = StructuredBlock(
        "metrics",
        "table",
        text,
        ("Chapter",),
        (Locator(1, start=0, end=boundary), Locator(2, start=boundary, end=len(text))),
        units=((len(header), boundary), (boundary, len(text))),
        repeat_context=header,
    )
    (parent,) = chunk_structured([table], child_budget=29, count_tokens=len)
    first, second = parent.children
    assert first.source_metadata["char_span"] == [0, boundary]
    assert second.source_metadata["char_span"] == [boundary, len(text)]
    assert first.content == header + row1
    assert second.content == header + row2
    assert second.source_metadata["pages"] == [2]
    assert second.source_metadata["title_path"] == ["Chapter"]
    assert all(c.token_count == len(c.content) <= 29 for c in parent.children)


def test_table_packing_leaves_room_for_a_header_but_never_truncates_a_row():
    rows = ("header\n", "aaaa\n", "bbbb\n", "cccc\n", "ddddd".upper() * 3)
    block = StructuredBlock("table", "table", "".join(rows), (), (), repeat_context=rows[0])
    (parent,) = chunk_structured([block], child_budget=15, count_tokens=len)
    assert [c.content for c in parent.children] == [
        rows[0] + rows[1],
        rows[0] + rows[2],
        rows[0] + rows[3],
        rows[4],
    ]


def test_oversize_atomic_table_row_gets_a_reference_not_a_partial_row():
    row = "private-looking-cell-value" * 10
    table = StructuredBlock("large-row", "table", row, (), (), units=((0, len(row)),))
    (parent,) = chunk_structured([table], child_budget=26, count_tokens=len)
    (child,) = parent.children
    assert parent.content == row
    assert child.source_metadata["strategy"] == "table_row_reference"
    assert child.source_metadata["char_span"] == [0, len(row)]
    assert "private-looking" not in child.content
    assert "large-row" in child.content


def test_code_is_whole_if_possible_and_only_splits_on_supplied_safe_units():
    unit1 = "def a():\n    return 1\n"
    unit2 = "def b():\n    return 2\n"
    code = unit1 + unit2
    whole = StructuredBlock(
        "functions", "code", code, (), (), units=((0, len(unit1)), (len(unit1), len(code)))
    )
    (complete,) = chunk_structured([whole], child_budget=len(code), count_tokens=len)
    assert [c.content for c in complete.children] == [code]
    assert complete.children[0].source_metadata["strategy"] == "code_whole"
    (split,) = chunk_structured([whole], child_budget=len(unit1), count_tokens=len)
    assert [c.content for c in split.children] == [unit1, unit2]
    assert [c.source_metadata["strategy"] for c in split.children] == ["code_units"] * 2
    assert split.content == code


def test_large_unstructured_code_uses_searchable_reference_and_full_parent():
    code = "def f():\n    name = '" + "x" * 600 + "'\n    return name\n"
    block = StructuredBlock(
        "fig-42", "code", code, ("Functions",), (Locator(3),), repeat_context="Function example"
    )
    (parent,) = chunk_structured([block], child_budget=80, count_tokens=len)
    (ref,) = parent.children
    assert parent.content == code
    assert ref.source_metadata["strategy"] == "code_reference"
    assert ref.source_metadata["char_span"] == [0, len(code)]
    assert ref.source_metadata["pages"] == [3]
    assert "fig-42" in ref.content
    assert "Function example" in ref.content
    assert "def f():" not in ref.content
    assert ref.token_count <= 80


def test_empty_image_uses_caption_without_changing_parent_content():
    image = StructuredBlock(
        "fig", "image", "", (), (Locator(2, start=0, end=0),), repeat_context="Pin layout"
    )
    (parent,) = chunk_structured([image], child_budget=20, count_tokens=len)
    (child,) = parent.children
    assert parent.content == ""
    assert child.content == "Pin layout"
    assert child.source_metadata["char_span"] == [0, 0]
    assert child.source_metadata["pages"] == [2]


@pytest.mark.parametrize("budget,overlap", [(0, 0), (5, -1)])
def test_invalid_budget_or_overlap(budget, overlap):
    with pytest.raises(ValueError):
        chunk_structured([], child_budget=budget, overlap=overlap)


def test_overlapping_atomic_ranges_are_rejected():
    block = StructuredBlock("broken", "table", "abcd", (), (), units=((0, 3), (2, 4)))
    with pytest.raises(ValueError, match="atomic ranges"):
        chunk_structured([block])
