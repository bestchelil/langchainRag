# -*- coding: utf-8 -*-
"""测试 app.services.table_postprocess：目录误判修正 + 结构质量标记。"""
import unittest

from backend.pdfchain.models.document import ElementData
from backend.pdfchain.services.table_postprocess import postprocess_tables


def _table(text: str, html: str | None, page: int = 1) -> ElementData:
    return ElementData(
        element_id=f"element_{page:06d}",
        category="Table",
        text=text,
        page_number=page,
        text_as_html=html,
        metadata={"text_as_html": html, "page_number": page},
    )


def _text(text: str) -> ElementData:
    return ElementData(element_id="element_000001", category="NarrativeText", text=text)


TOC_TEXT = (
    "- 章 实验平台简介........400\n"
    "1,DNESP32S3 开发板资源初探........1\n"
    "1.1.1 硬件设计特点........2\n"
    "1.1.2 硬件整体框图........3"
)

GOOD_HTML = "<table><tbody><tr><td>a</td><td>b</td></tr><tr><td>c</td><td>d</td></tr></tbody></table>"
PARTIAL_HTML = "<table><tbody><tr><td>a</td><td></td></tr><tr><td>c</td><td>d</td></tr></tbody></table>"
POOR_SPARSE_HTML = "<table><tbody><tr><td>a</td><td></td></tr><tr><td></td><td></td></tr></tbody></table>"
POOR_SINGLE_HTML = "<table><tbody><tr><td>05</td></tr></tbody></table>"


class TestTocReclassify(unittest.TestCase):
    def test_toc_reclassified_to_listitem(self):
        elements, stats = postprocess_tables([_table(TOC_TEXT, "<table><tbody>x</tbody></table>")])
        e = elements[0]
        self.assertEqual(e.category, "ListItem")
        self.assertTrue(e.metadata.get("is_toc"))
        self.assertIsNone(e.text_as_html)
        self.assertIsNone(e.metadata.get("text_as_html"))
        self.assertEqual(stats["reclassified_toc"], 1)

    def test_normal_table_not_reclassified(self):
        elements, stats = postprocess_tables([_table("项目 说明 产品型号", GOOD_HTML)])
        self.assertEqual(elements[0].category, "Table")
        self.assertNotIn("is_toc", elements[0].metadata)
        self.assertEqual(stats["reclassified_toc"], 0)

    def test_toc_detect_disabled(self):
        elements, stats = postprocess_tables(
            [_table(TOC_TEXT, "<table><tbody>x</tbody></table>")], toc_detect=False
        )
        self.assertEqual(elements[0].category, "Table")
        self.assertEqual(stats["reclassified_toc"], 0)

    def test_non_table_passes_through(self):
        t = _text("普通文本")
        elements, _ = postprocess_tables([t])
        self.assertEqual(elements[0], t)


class TestStructureQuality(unittest.TestCase):
    def test_good_when_no_empty_cells(self):
        elements, stats = postprocess_tables([_table("a b c d", GOOD_HTML)])
        self.assertEqual(elements[0].metadata["table_structure_quality"], "good")
        self.assertEqual(stats["quality"]["good"], 1)

    def test_partial_when_some_empty_cells(self):
        elements, _ = postprocess_tables([_table("a c d", PARTIAL_HTML)])
        self.assertEqual(elements[0].metadata["table_structure_quality"], "partial")

    def test_poor_when_sparse(self):
        elements, _ = postprocess_tables([_table("a", POOR_SPARSE_HTML)])
        self.assertEqual(elements[0].metadata["table_structure_quality"], "poor")

    def test_poor_when_single_cell(self):
        elements, _ = postprocess_tables([_table("05", POOR_SINGLE_HTML)])
        self.assertEqual(elements[0].metadata["table_structure_quality"], "poor")

    def test_poor_when_html_missing(self):
        elements, _ = postprocess_tables([_table("只有文本", None)])
        self.assertEqual(elements[0].metadata["table_structure_quality"], "poor")

    def test_quality_mark_disabled(self):
        elements, _ = postprocess_tables([_table("a b", GOOD_HTML)], quality_mark=False)
        self.assertNotIn("table_structure_quality", elements[0].metadata)


if __name__ == "__main__":
    unittest.main()
