# -*- coding: utf-8 -*-
"""测试跨页表格合并：续表识别、页眉行剥离、元数据标记。"""
import unittest

from backend.pdfchain.models.document import ElementData
from backend.pdfchain.services.table_merge import merge_cross_page_tables

LAYOUT_H = 1000.0
LAYOUT_W = 500.0


def _coords(top: float, bottom: float) -> dict:
    return {
        "points": [[0, top], [LAYOUT_W, top], [LAYOUT_W, bottom], [0, bottom]],
        "system": "PixelSpace",
        "layout_width": LAYOUT_W,
        "layout_height": LAYOUT_H,
    }


def _table(page, top, bottom, element_id, html, text=""):
    return ElementData(
        element_id=element_id,
        category="Table",
        page_number=page,
        coordinates=_coords(top, bottom),
        text_as_html=html,
        text=text,
    )


def _header(page, text, eid=None):
    return ElementData(
        element_id=eid or f"header_{page}",
        category="Header",
        page_number=page,
        coordinates=_coords(20, 40),  # top ratio 0.02 < 0.10
        text=text,
    )


HEADER_TEXT = "正点原子 DNESP32S3 开发板教程"  # normalized -> 正点原子DNESP32S3开发板教程


def _base_headers():
    return [
        _header(1, HEADER_TEXT),
        _header(2, HEADER_TEXT),
        _header(3, HEADER_TEXT),
    ]


class TestMergeCrossPageTables(unittest.TestCase):
    def test_merges_continuation_into_previous_page(self):
        prev = _table(
            1, 500, 950, "element_000001",
            "<html><body><table>"
            "<tr><td>资源</td><td>数量</td><td>说明</td></tr>"
            "<tr><td>模组</td><td>1个</td><td>ROM:384KB;</td></tr>"
            "</table></body></html>",
            text="资源\n数量\n说明\n模组\n1个\nROM:384KB;",
        )
        cont = _table(
            2, 30, 300, "element_000002",
            "<html><body><table>"
            "<tr><td>正点原子DNESP32S3开发板教程</td></tr>"
            "<tr><td>EEPROM</td><td>1个</td><td>2Kb</td></tr>"
            "</table></body></html>",
            text="正点原子DNESP32S3开发板教程\nEEPROM\n1个\n2Kb",
        )
        elements, stats = merge_cross_page_tables(
            _base_headers() + [prev, cont]
        )
        self.assertEqual(stats["merged"], 1)
        self.assertEqual(stats["stripped_headers"], 1)

        # 前页表格：合并后 HTML 不含页眉行，含前页表头 + 前后两段数据行
        self.assertNotIn("正点原子", prev.text_as_html)
        self.assertIn("<td>资源</td>", prev.text_as_html)
        self.assertIn("<td>EEPROM</td>", prev.text_as_html)
        self.assertTrue(prev.metadata["cross_page"])
        self.assertEqual(prev.metadata["page_end"], 2)
        self.assertEqual(prev.metadata["merged_from"], ["element_000002"])
        self.assertNotIn("正点原子", prev.text)

        # 续表：标记为 continuation，不丢原数据
        self.assertTrue(cont.metadata["is_continuation"])
        self.assertEqual(cont.metadata["continuation_of"], "element_000001")
        self.assertEqual(cont.metadata["merged_into"], "element_000001")
        self.assertTrue(cont.metadata["header_removed"])

    def test_does_not_merge_single_page_table(self):
        single = _table(
            3, 500, 700, "element_000003",
            "<html><body><table><tr><td>a</td></tr></table></body></html>",
            text="a",
        )
        elements, stats = merge_cross_page_tables(_base_headers() + [single])
        self.assertEqual(stats["merged"], 0)
        self.assertNotIn("cross_page", single.metadata)

    def test_does_not_merge_without_prev_page_table(self):
        # 页 4 有续表，但页 3 无表格 -> 不合并
        orphan = _table(
            4, 30, 300, "element_000004",
            "<html><body><table>"
            "<tr><td>正点原子DNESP32S3开发板教程</td></tr>"
            "<tr><td>x</td></tr>"
            "</table></body></html>",
            text="正点原子DNESP32S3开发板教程\nx",
        )
        elements, stats = merge_cross_page_tables(_base_headers() + [orphan])
        self.assertEqual(stats["merged"], 0)
        self.assertNotIn("is_continuation", orphan.metadata)

    def test_requires_prev_page_table_near_bottom(self):
        # 前页表格不贴底（bottom ratio 0.5 < 0.85）-> 不合并
        prev = _table(5, 100, 500, "element_000005",
                      "<html><body><table><tr><td>h</td></tr></table></body></html>", text="h")
        cont = _table(6, 30, 300, "element_000006",
                      "<html><body><table><tr><td>正点原子DNESP32S3开发板教程</td></tr>"
                      "<tr><td>y</td></tr></table></body></html>",
                      text="正点原子DNESP32S3开发板教程\ny")
        elements, stats = merge_cross_page_tables(_base_headers() + [prev, cont])
        self.assertEqual(stats["merged"], 0)
        self.assertNotIn("cross_page", prev.metadata)

    def test_disabled_flag_is_noop(self):
        prev = _table(7, 500, 950, "element_000007",
                      "<html><body><table><tr><td>h</td></tr></table></body></html>", text="h")
        cont = _table(8, 30, 300, "element_000008",
                      "<html><body><table><tr><td>正点原子DNESP32S3开发板教程</td></tr>"
                      "<tr><td>z</td></tr></table></body></html>",
                      text="正点原子DNESP32S3开发板教程\nz")
        elements, stats = merge_cross_page_tables(
            _base_headers() + [prev, cont], enabled=False
        )
        self.assertEqual(stats["merged"], 0)
        self.assertEqual(prev.text_as_html, "<html><body><table><tr><td>h</td></tr></table></body></html>")


if __name__ == "__main__":
    unittest.main()
