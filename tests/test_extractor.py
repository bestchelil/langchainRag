import unittest
from pathlib import Path

from docx import Document

from backend.app.services.extractor import (
    Block,
    _classify_block,
    _merge_adjacent_code,
    extract_text,
)


class ExtractorTest(unittest.TestCase):
    def test_txt(self) -> None:
        path = Path(__file__).resolve().parent / ".tmp" / "extract.txt"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("你好，技术文档", encoding="utf-8")
        self.assertEqual(extract_text(path, "txt"), "你好，技术文档")

    def test_docx(self) -> None:
        path = Path(__file__).resolve().parent / ".tmp" / "extract.docx"
        path.parent.mkdir(parents=True, exist_ok=True)
        doc = Document()
        doc.add_paragraph("第一段")
        doc.add_paragraph("第二段")
        doc.save(str(path))  # Path 转换为 str
        text = extract_text(path, "docx")
        self.assertIn("第一段", text)
        self.assertIn("第二段", text)


class ClassifyBlockTest(unittest.TestCase):
    """_classify_block：编号正则→title、等宽字体/启发式→code、其余→text。"""

    def test_numbered_heading_is_title(self) -> None:
        self.assertEqual(_classify_block("1.1 认识 LVGL", set()), "title")
        self.assertEqual(_classify_block("2.3.1 小节", set()), "title")

    def test_chapter_heading_is_title(self) -> None:
        self.assertEqual(_classify_block("第一章 概述", set()), "title")

    def test_figure_caption_is_not_title(self) -> None:
        # 图表题「图 X」被 heading_level 排除，且非代码 → 落 text
        self.assertEqual(_classify_block("图 2.3.3 打开 C99 模式", set()), "text")

    def test_mono_font_is_code(self) -> None:
        # 等宽字体是代码块强信号（即使文本本身无 C 特征）
        self.assertEqual(_classify_block("int a = 1;", {"CourierNewPSMT"}), "code")

    def test_preprocessor_heuristic_is_code(self) -> None:
        self.assertEqual(_classify_block('#include "lvgl.h"', set()), "code")

    def test_plain_prose_is_text(self) -> None:
        self.assertEqual(_classify_block("这是正文。", set()), "text")


class MergeAdjacentCodeTest(unittest.TestCase):
    """_merge_adjacent_code：同页纵向相邻 code 块合并，不跨页/不跨类型。"""

    def _code(self, page, y0, y1, text):
        return Block(page=page, bbox=(0.0, y0, 100.0, y1), block_type="code", text=text)

    def test_adjacent_code_merged(self) -> None:
        blocks = [
            self._code(1, 0.0, 10.0, '#include "lvgl.h"'),
            self._code(1, 20.0, 30.0, "void f(void) {}"),
        ]
        merged = _merge_adjacent_code(blocks)
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0].text, '#include "lvgl.h"\nvoid f(void) {}')
        # 合并后 bbox 覆盖两块的包围盒
        self.assertEqual(merged[0].bbox, (0.0, 0.0, 100.0, 30.0))

    def test_large_gap_not_merged(self) -> None:
        blocks = [
            self._code(1, 0.0, 10.0, "a"),
            self._code(1, 60.0, 70.0, "b"),  # gap = 50 > 30
        ]
        self.assertEqual(len(_merge_adjacent_code(blocks)), 2)

    def test_cross_page_not_merged(self) -> None:
        blocks = [
            self._code(1, 0.0, 10.0, "a"),
            self._code(2, 20.0, 30.0, "b"),
        ]
        self.assertEqual(len(_merge_adjacent_code(blocks)), 2)

    def test_different_type_not_merged(self) -> None:
        code = self._code(1, 0.0, 10.0, "a")
        text = Block(page=1, bbox=(0.0, 20.0, 100.0, 30.0), block_type="text", text="正文")
        merged = _merge_adjacent_code([code, text, self._code(1, 40.0, 50.0, "b")])
        self.assertEqual(len(merged), 3)  # text 隔断两侧 code，不合并


if __name__ == "__main__":
    unittest.main()
