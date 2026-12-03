# -*- coding: utf-8 -*-
"""页眉/页脚去噪（header_footer_filter）的单元测试。"""
import os
import shutil
import unittest
from uuid import uuid4
from pathlib import Path

from backend.pdfchain.models.document import ElementData
from backend.pdfchain.services.header_footer_filter import filter_header_footer

# 注意：DSH 沙箱下系统临时目录建出的子目录不可写（0o700 DACL），
# 所以测试临时目录放在仓库内 tests/ 下。
_TMP_ROOT = Path(__file__).resolve().parent / "_tmp_header_footer"

LAYOUT_W = 1000
LAYOUT_H = 1000


def _el(
    element_id: str,
    text: str,
    page: int,
    category: str = "Title",
    y_min: float | None = None,
    y_max: float | None = None,
    image_path: str | None = None,
) -> ElementData:
    coords = None
    if y_min is not None and y_max is not None:
        coords = {
            "points": [
                [100.0, y_min * LAYOUT_H],
                [100.0, y_max * LAYOUT_H],
                [900.0, y_max * LAYOUT_H],
                [900.0, y_min * LAYOUT_H],
            ],
            "system": "PixelSpace",
            "layout_width": LAYOUT_W,
            "layout_height": LAYOUT_H,
        }
    return ElementData(
        element_id=element_id,
        original_element_id=None,
        category=category,
        text=text,
        page_number=page,
        coordinates=coords,
        image_path=image_path,
        metadata={},
    )


class TestHeaderFooterFilter(unittest.TestCase):
    def setUp(self):
        _TMP_ROOT.mkdir(parents=True, exist_ok=True)
        # 不用 tempfile.mkdtemp：它按 0o700 建目录，在 DSH 沙箱里不可写
        self.tmp = str(_TMP_ROOT / f"case_{uuid4().hex[:8]}")
        os.makedirs(self.tmp, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_repeating_header_removed(self):
        # 3 页顶部重复同一页眉（类型还不稳定：Title / Header / NarrativeText）
        els = [
            _el("e1", "DNESP32S3 硬件参考手册", 1, "Title", 0.06, 0.078),
            _el("e2", "DNESP32S3 硬件参考手册", 2, "Header", 0.06, 0.078),
            _el("e3", "DNESP32S3 硬件参考手册", 3, "NarrativeText", 0.06, 0.078),
            _el("e4", "第一章 实验平台简介", 1, "Title", 0.30, 0.33),
        ]
        result, stats = filter_header_footer(els, page_count=3)
        self.assertEqual(stats["removed"], 3)
        # 标成 Header 的那条走 header_category，另两条走跨页重复
        self.assertEqual(stats["removed_by_rule"].get("header_category"), 1)
        self.assertEqual(stats["removed_by_rule"].get("repeating_band_text"), 2)
        self.assertEqual([e.element_id for e in result], ["e4"])

    def test_page_number_footer_removed(self):
        els = [
            _el("e1", "I", 1, "Footer", 0.918, 0.929),
            _el("e2", "12", 2, "UncategorizedText", 0.918, 0.929),
            _el("e3", "- 13 -", 3, "UncategorizedText", 0.918, 0.929),
            _el("e4", "第 4 页", 4, "UncategorizedText", 0.918, 0.929),
        ]
        result, stats = filter_header_footer(els, page_count=4)
        self.assertEqual(result, [])
        self.assertEqual(stats["removed_by_rule"].get("page_number"), 4)

    def test_element_crossing_band_boundary_kept(self):
        # 顶部元素压进正文区（y_max 0.126 > 0.12）→ 不删，即使文本重复
        els = [
            _el("e1", "重复的正文句子", 1, "NarrativeText", 0.10, 0.126),
            _el("e2", "重复的正文句子", 2, "NarrativeText", 0.10, 0.126),
            _el("e3", "重复的正文句子", 3, "NarrativeText", 0.10, 0.126),
        ]
        result, stats = filter_header_footer(els, page_count=3)
        self.assertEqual(len(result), 3)
        self.assertEqual(stats["removed"], 0)

    def test_repeating_text_in_body_kept(self):
        # 页面中部重复文本（不在版带内）不动
        els = [
            _el("e1", "正点原子 DNESP32S3 开发板教程", 1, "NarrativeText", 0.40, 0.42),
            _el("e2", "正点原子 DNESP32S3 开发板教程", 2, "NarrativeText", 0.40, 0.42),
            _el("e3", "正点原子 DNESP32S3 开发板教程", 3, "NarrativeText", 0.40, 0.42),
        ]
        result, _ = filter_header_footer(els, page_count=3)
        self.assertEqual(len(result), 3)

    def test_single_page_kept(self):
        # 只出现 1 页的页眉文本（如封面）不删；但页脚页码仍删
        els = [
            _el("e1", "硬件参考手册", 1, "Title", 0.06, 0.078),
            _el("e2", "硬件参考手册", 2, "Title", 0.30, 0.33),
            _el("e3", "1", 1, "UncategorizedText", 0.918, 0.929),
        ]
        result, _ = filter_header_footer(els, page_count=2)
        self.assertEqual([e.element_id for e in result], ["e1", "e2"])

    def test_consecutive_running_header_removed(self):
        # 每章换一次的运行页眉：只在第 5-7 页出现，未达重复比例，但连续 3 页
        els = [
            _el(f"h{i}", "第二章 实验平台硬件资源详解", i, "Title", 0.06, 0.078)
            for i in range(5, 8)
        ] + [
            _el(f"t{i}", f"正文内容{i}", i, "NarrativeText", 0.30, 0.35)
            for i in range(5, 8)
        ]
        result, stats = filter_header_footer(els, page_count=12)
        self.assertEqual(stats["removed_by_rule"].get("consecutive_band_text"), 3)
        self.assertEqual([e.element_id for e in result], ["t5", "t6", "t7"])

    def test_long_sentence_repeated_not_removed_by_consecutive(self):
        # 连续出现但带句末标点的长句 → 不当页眉删（防误伤重复正文）
        sentence = "这是一段在页面顶部重复出现的正文说明文字，用于验证保护逻辑是否生效。"
        els = [
            _el(f"e{i}", sentence, i, "NarrativeText", 0.06, 0.078)
            for i in range(1, 4)
        ]
        result, _ = filter_header_footer(els, page_count=6)
        self.assertEqual(len(result), 3)

    def test_header_category_stripped(self):
        # 版带内 Unstructured 标成 Header 的元素直接删（哪怕只出现一次）
        els = [_el("e1", "某页页眉", 1, "Header", 0.06, 0.078)]
        result, stats = filter_header_footer(els, page_count=10)
        self.assertEqual(result, [])
        self.assertEqual(stats["removed_by_rule"].get("header_category"), 1)

    def test_table_in_footer_band_kept(self):
        # 表格永不删除，即使落在页脚带
        els = [_el("e1", "表格内容", 1, "Table", 0.92, 0.99)]
        result, _ = filter_header_footer(els, page_count=1)
        self.assertEqual(len(result), 1)

    def test_removed_image_file_deleted(self):
        p = os.path.join(self.tmp, "hdr.jpg")
        with open(p, "wb") as f:
            f.write(b"header-logo")
        els = [
            _el("e1", "DNESP32S3 硬件参考手册", 1, "Image", 0.06, 0.085, image_path=p),
        ] + [
            _el(f"e{i}", "DNESP32S3 硬件参考手册", i, "Title", 0.06, 0.078)
            for i in range(2, 4)
        ]
        result, stats = filter_header_footer(els, page_count=3)
        self.assertEqual(result, [])
        self.assertEqual(stats["removed_files"], 1)
        self.assertFalse(os.path.exists(p))

    def test_shared_image_file_kept_when_referenced(self):
        p = os.path.join(self.tmp, "shared.jpg")
        with open(p, "wb") as f:
            f.write(b"shared")
        els = [
            _el("e1", "页眉标题", 1, "Image", 0.06, 0.085, image_path=p),
            _el("e2", "页眉标题", 2, "Image", 0.06, 0.085, image_path=p),
            _el("e3", "正文配图", 3, "Image", 0.40, 0.60, image_path=p),
        ]
        filter_header_footer(els, page_count=3)
        self.assertTrue(os.path.exists(p))

    def test_disabled_no_change(self):
        els = [_el("e1", "页眉", 1, "Title", 0.06, 0.078)]
        result, stats = filter_header_footer(els, page_count=10, enabled=False)
        self.assertEqual(len(result), 1)
        self.assertEqual(stats["removed"], 0)

    def test_no_page_count_fallback(self):
        els = [
            _el(f"e{i}", "页眉标题", i, "Title", 0.06, 0.078) for i in range(1, 4)
        ]
        result, stats = filter_header_footer(els, page_count=None)
        self.assertEqual(result, [])
        self.assertEqual(stats["repeat_threshold"], 3)


if __name__ == "__main__":
    unittest.main()
