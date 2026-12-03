import json

import pytest

from backend.app.services.pdf_document_model import Atom, DocumentGraph, Edge
from backend.app.services.structured_chunker import Locator
from backend.app.services.structured_chunker_v2 import chunk_document_graph


def _atom(
    name,
    text,
    *,
    kind="prose",
    order=0,
    section="s1",
    sources=None,
    units=(),
    repeat="",
    attrs=None,
):
    return Atom(
        name,
        kind,
        text,
        (Locator(1, (1, 2, 3, 4), 0, len(text)),) if sources is None else sources,
        units,
        repeat,
        section,
        (f"Title {section}",),
        order,
        attrs or {},
        (),
    )


def _children(*atoms, edges=(), **kwargs):
    return [
        c
        for p in chunk_document_graph(DocumentGraph(atoms, (), edges), **kwargs)
        for c in p.children
    ]


def _coverage(atom, children, budget, count=lambda text: len(text.encode("utf-8"))):
    previous = 0
    for child in children:
        meta = child.source_metadata
        start, end = meta["char_span"]
        assert start == previous < end
        assert atom.text[start:end] in child.content
        assert 0 <= child.token_count == count(child.content) <= budget
        assert meta["rule_version"] == "structured-v2"
        assert meta["atom_id"] == atom.atom_id
        assert not meta["strategy"].endswith("_reference")
        previous = end
    assert previous == len(atom.text)


@pytest.mark.parametrize("kind", ["prose", "listitem", "code", "table", "figure"])
def test_single_oversized_units_cover_the_middle_under_a_hard_budget(kind):
    text = "甲乙丙" * 20 + "关键字" + "丁戊己" * 20
    atom = _atom(
        kind,
        text,
        kind=kind,
        units=((0, len(text)),),
        repeat="列1 | 列2" if kind == "table" else "",
    )
    children = _children(atom, child_budget=30)
    _coverage(atom, children, 30)
    assert len(children) > 2
    assert any("关键词"[:1] in child.content for child in children)
    for child in children:
        start, end = child.source_metadata["char_span"]
        assert child.source_metadata["source_locations"] == [
            {"page": 1, "bbox": [1, 2, 3, 4], "start": start, "end": end}
        ]


def test_parent_overlap_is_section_local_and_not_indexed_twice():
    first = _atom("first", "a" * 510)
    tail = _atom("tail", "b" * 500, order=1, attrs={"important": [1]})
    next_ = _atom("next", "c" * 300, order=2)
    third = _atom("third", "D", section="other", order=3)
    graph = DocumentGraph((next_, tail, first, third), (), ())
    parents = chunk_document_graph(graph, overlap=1)
    assert [p.source_metadata["atom_ids"] for p in parents] == [
        ["first", "tail"],
        ["tail", "next"],
        ["third"],
    ]
    assert parents[1].source_metadata["primary_atom_ids"] == ["next"]
    assert parents[1].source_metadata["overlap_atom_ids"] == ["tail"]
    assert parents[1].source_metadata["flags"] == ["overlap_atom"]
    assert parents[1].source_metadata["atom_views"][0]["attrs"] == {"important": [1]}
    assert parents[1].source_metadata["atom_views"][1]["char_span"] == [502, 802]
    assert parents[1].source_metadata["source_locations"][-1]["start"] == 502
    indexed = [child for p in parents for child in p.children]
    assert [child.source_metadata["atom_id"] for child in indexed] == [
        "first",
        "tail",
        "next",
        "third",
    ]
    assert [child.seq for child in indexed] == [0, 1, 2, 3]
    assert [child.parent_seq for child in indexed] == [0, 0, 1, 2]
    assert [p.source_metadata["atom_ids"] for p in chunk_document_graph(graph)] == [
        ["first", "tail"],
        ["next"],
        ["third"],
    ]
    json.dumps([p.source_metadata for p in parents])


def test_table_group_boundaries_repeat_header_and_use_page_local_row_geometry():
    rows = [
        {"row": 0, "page": 1, "cells": ["Name", "Value"], "y0": 1, "y1": 2},
        {"row": 1, "page": 1, "cells": ["A", "One"], "y0": 2, "y1": 3},
        {"row": 0, "page": 2, "cells": ["Name", "Value"], "y0": 3, "y1": 4},
        {"row": 1, "page": 2, "cells": ["Group"], "role": "group", "y0": 4, "y1": 5},
        {
            "row": 2,
            "page": 2,
            "cells": ["B", "Two"],
            "y0": 5,
            "y1": 6,
            "cell_sources": [{"bbox": [1, 5, 2, 6]}],
        },
    ]
    text = "Name | Value\nA | One\nGroup\nB | Two"
    table = _atom(
        "table",
        text,
        kind="table",
        units=((0, 12), (13, 20), (21, 26), (27, 34)),
        repeat="Name | Value",
        sources=(Locator(1, (0, 1, 9, 3), 0, 20), Locator(2, (1, 3, 8, 6), 21, 34)),
        attrs={
            "header": ["Name", "Value"],
            "rows": rows,
            "continuity": {"header_repeated_on_continuation": True},
            "caption": "表 1",
        },
    )
    children = _children(table, child_budget=50)
    _coverage(table, children, 50)
    assert len(children) == 2
    assert all("Name | Value" in child.content for child in children)
    assert "Group" not in children[0].content
    assert [c.source_metadata["pages"] for c in children] == [[1], [2]]
    assert children[1].source_metadata["row_bboxes"] == [
        {"page": 2, "row": 1, "bbox": [1, 4, 8, 5], "cell_sources": []},
        {"page": 2, "row": 2, "bbox": None, "cell_sources": [{"bbox": [1, 5, 2, 6]}]},
    ]


def test_figure_caption_relation_and_backref_context_survive_filtering():
    heading = _atom("section-title", "Not a retrieval row", attrs={"role": "heading"})
    toc = _atom("toc", "Not a retrieval row", kind="toc", order=1)
    decor = _atom("decor", "Not a retrieval row", kind="decor", order=2)
    caption = _atom("caption", "图1 编辑界面", kind="caption", order=3)
    figure = _atom(
        "figure",
        "图1 编辑界面\n按钮确定",
        kind="figure",
        order=4,
        attrs={"caption": caption.text, "lead_in": "示意图如下", "file": "images/figure.png"},
    )
    ref = _atom("ref", "上图显示配置。", order=5)
    caption_edge = Edge("caption", "figure", "caption_of", {"text": caption.text})
    backref_edge = Edge("ref", "figure", "back_ref_to", {"text": "上图"})
    children = _children(
        heading, toc, decor, caption, figure, ref, edges=(caption_edge, backref_edge)
    )
    assert [c.block_type for c in children] == ["figure", "prose"]
    assert [c.source_metadata["doc_order"] for c in children] == [4, 5]
    assert children[0].content.count(caption.text) == 1
    assert "按钮确定" in children[0].content and "示意图如下" in children[0].content
    assert caption.text in children[1].content
    assert children[0].source_metadata["relations"] == [vars(caption_edge), vars(backref_edge)]
    assert children[1].source_metadata["relations"] == [vars(backref_edge)]
    json.dumps(children[0].source_metadata)


def test_code_uses_line_numbers_and_includes_each_page_band():
    left = "int lookup(int x) {\n    return x +\n"
    right = "        3 + 4 + 5 + 6 + 7;\n}\n"
    atom = _atom(
        "code",
        left + right,
        kind="code",
        attrs={"lead_in": "示例查找"},
        sources=(
            Locator(7, (0, 1, 2, 3), 0, len(left)),
            Locator(8, (0, 1, 2, 3), len(left), len(left + right)),
        ),
    )
    children = _children(atom, child_budget=40, count_tokens=len)
    _coverage(atom, children, 40, len)
    assert [child.source_metadata["line_range"] for child in children] == [[1, 2], [3, 4]]
    assert [child.source_metadata["pages"] for child in children] == [[7], [8]]
    assert all(child.source_metadata["strategy"] == "code_lines" for child in children)


def test_storage_byte_ceiling_is_independent_of_the_token_counter():
    atom = _atom("big", "字" * 25_000)
    children = _children(atom, child_budget=23, count_tokens=lambda _: 1)
    _coverage(atom, children, 23, lambda _: 1)
    assert len(children) > 1
    assert all(len(c.content.encode("utf-8")) <= 65_535 for c in children)


def test_too_small_for_one_code_point_raises_instead_of_dropping_text():
    with pytest.raises(ValueError, match="child_budget cannot fit text at offset 0"):
        _children(_atom("tiny", "中"), child_budget=1)
    with pytest.raises(ValueError, match="overlap must be 0 or 1"):
        _children(_atom("tiny", "a"), overlap=2)


def test_enrichment_emits_extra_description_child_without_touching_canonical():
    code = _atom(
        "code",
        "int init(void) { return 0; }",
        kind="code",
        attrs={"lead_in": "初始化示例"},
    )
    children = _children(code, enrichment={"code": "初始化一个整数并返回 0。"})
    assert [c.source_metadata["strategy"] for c in children] == ["code_whole", "ai_description"]
    canonical, desc = children
    assert canonical.source_metadata["char_span"] == [0, len(code.text)]
    assert code.text in canonical.content
    assert desc.source_metadata["strategy"] == "ai_description"
    assert desc.source_metadata["description_kind"] == "code"
    assert desc.source_metadata["atom_id"] == "code"
    assert "ai_description" in desc.source_metadata["flags"]
    assert desc.block_type == "code"
    assert "初始化一个整数并返回 0。" in desc.content
    assert desc.anchor_id == canonical.anchor_id
    json.dumps(desc.source_metadata)


def test_enrichment_ignores_unknown_atom_ids_and_blank_descriptions():
    atom = _atom("prose", "普通文本。")
    children = _children(atom, enrichment={"missing": "无", "prose": "   "})
    assert all(c.source_metadata["strategy"] != "ai_description" for c in children)


def test_figure_enrichment_keeps_figure_block_type_and_caption_context():
    figure = _atom(
        "figure",
        "图1 编辑界面\n按钮确定",
        kind="figure",
        attrs={"caption": "图1 编辑界面"},
    )
    children = _children(figure, enrichment={"figure": "展示编辑界面的按钮布局。"})
    assert [c.block_type for c in children] == ["figure", "figure"]
    assert children[1].source_metadata["description_kind"] == "figure"
    assert "图1 编辑界面" in children[1].content
