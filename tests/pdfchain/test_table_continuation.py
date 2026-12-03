# -*- coding: utf-8 -*-
"""测试表格续行修复：溢出行并回 + 规格续行并回。"""
import unittest

from backend.pdfchain.models.document import ElementData
from backend.pdfchain.services.table_continuation import fix_continuation_rows


def _table(element_id, html, category="Table", metadata=None):
    return ElementData(
        element_id=element_id,
        category=category,
        page_number=1,
        text_as_html=html,
        metadata=metadata or {},
    )


WRAP = lambda body: f"<html><body><table>{body}</table></body></html>"


class TestFixContinuationRows(unittest.TestCase):
    def test_merges_stray_row_into_previous_last_cell(self):
        e = _table(
            "e1",
            WRAP(
                "<tr><td>资源</td><td>数量</td><td>说明</td></tr>"
                "<tr><td>SPILCD 接口</td><td>1个</td><td>可接NRF24L01模块</td></tr>"
                "<tr><td>（无线模块接）</td><td></td><td></td></tr>"
                "<tr><td>蜂鸣器</td><td>1个</td><td>有源蜂鸣器</td></tr>"
            ),
        )
        els, stats = fix_continuation_rows([e])
        self.assertEqual(stats["merged_stray_rows"], 1)
        html = e.text_as_html
        self.assertNotIn("（无线模块接）</td><td></td><td></td>", html)
        self.assertIn("可接NRF24L01模块（无线模块接）", html)
        self.assertIn("<td>蜂鸣器</td>", html)
        # 行数从 4 减为 3
        import re
        self.assertEqual(len(re.findall(r"<tr", html)), 3)

    def test_merges_spec_overflow_back_to_previous_row(self):
        e = _table(
            "e2",
            WRAP(
                "<tr><td>资源</td><td>数量</td><td>说明</td></tr>"
                "<tr><td>模组</td><td>1个</td><td>ATK-MWS3S; ROM:384KB; SRAM:512KB;</td></tr>"
                "<tr><td>EEPROM</td><td>1个</td><td>FLASH:16MB;PSRAM:8MB; 2Kb（256B）</td></tr>"
            ),
        )
        els, stats = fix_continuation_rows([e])
        self.assertEqual(stats["merged_spec_overflow"], 1)
        html = e.text_as_html
        self.assertIn(
            "ATK-MWS3S; ROM:384KB; SRAM:512KB; FLASH:16MB;PSRAM:8MB;", html
        )
        self.assertIn("<td>2Kb（256B）</td>", html)
        self.assertNotIn("FLASH:16MB;PSRAM:8MB; 2Kb", html)

    def test_skips_non_table(self):
        e = _table("e3", "", category="NarrativeText")
        els, stats = fix_continuation_rows([e])
        self.assertEqual(stats["merged_stray_rows"], 0)
        self.assertEqual(stats["merged_spec_overflow"], 0)

    def test_disabled_is_noop(self):
        html = WRAP(
            "<tr><td>SPILCD</td><td>1个</td><td>x</td></tr>"
            "<tr><td>（续）</td><td></td><td></td></tr>"
        )
        e = _table("e4", html)
        els, stats = fix_continuation_rows([e], enabled=False)
        self.assertEqual(stats["merged_stray_rows"], 0)
        self.assertEqual(e.text_as_html, html)

    def test_skips_continuation_elements(self):
        e = _table(
            "e5",
            WRAP("<tr><td>a</td><td></td><td></td></tr>"),
            metadata={"is_continuation": True},
        )
        els, stats = fix_continuation_rows([e])
        self.assertEqual(stats["merged_stray_rows"], 0)
        self.assertIn("<td>a</td><td></td><td></td>", e.text_as_html)

    def test_single_cell_title_row_not_merged(self):
        # colspan 单格标题行不应被当作溢出行
        e = _table(
            "e6",
            WRAP(
                "<tr><td colspan=\"3\">ATK-MWS3S 内部资源</td></tr>"
                "<tr><td>内核</td><td>Xtensa</td><td>12位ADC</td></tr>"
            ),
        )
        els, stats = fix_continuation_rows([e])
        self.assertEqual(stats["merged_stray_rows"], 0)
        self.assertIn('colspan="3"', e.text_as_html)


if __name__ == "__main__":
    unittest.main()
