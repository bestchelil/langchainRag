"""pdfchain_adapter 适配层单测：类别映射 / 标题边界 / 原子性 / 坐标转换。

不依赖 unstructured / RapidOCR，只用 types.SimpleNamespace 伪造 ElementData 形状。
"""

import unittest
from types import SimpleNamespace

from backend.app.services.extractor import heading_level, looks_like_code
from backend.app.services.pdfchain_adapter import _points_to_bbox, elements_to_blocks


def _el(category, text, *, page=1, depth=None, points=None, eid=None):
    """伪造一个与 backend.pdfchain ElementData 字段形状一致的对象。"""
    return SimpleNamespace(
        category=category,
        text=text,
        page_number=page,
        category_depth=depth,
        coordinates={"points": points} if points else None,
        element_id=eid,
    )


class PointsToBboxTest(unittest.TestCase):
    def test_none_or_empty_coordinates(self) -> None:
        self.assertIsNone(_points_to_bbox(None))
        self.assertIsNone(_points_to_bbox({"points": []}))

    def test_bbox_from_points_min_max(self) -> None:
        bbox = _points_to_bbox({"points": [[1.0, 8.0], [5.0, 2.0], [3.0, 4.0]]})
        self.assertEqual(bbox, (1.0, 2.0, 5.0, 8.0))

    def test_bad_points_returns_none(self) -> None:
        self.assertIsNone(_points_to_bbox({"points": [["a", "b"]]}))


class HeadingLevelTest(unittest.TestCase):
    """编号正则推断标题层级（category_depth 实测全为 None，不可用）。"""

    def test_chapter_heading_is_level1(self) -> None:
        self.assertEqual(heading_level("第一章 认识 LVGL"), 1)
        self.assertEqual(heading_level("第 2 章 移植"), 1)

    def test_section_heading_is_level2(self) -> None:
        self.assertEqual(heading_level("1.1 认识 LVGL"), 2)
        self.assertEqual(heading_level("2.4 移植官方源码"), 2)

    def test_subsection_heading_is_level3(self) -> None:
        self.assertEqual(heading_level("1.2.1 小节"), 3)

    def test_figure_table_caption_is_not_heading(self) -> None:
        self.assertIsNone(heading_level("图 2.3.3 打开 C99 模式"))
        self.assertIsNone(heading_level("表 1.2.1 寄存器"))

    def test_single_level_list_is_not_heading(self) -> None:
        # 单级编号列表「1. examples 文件夹」不是多级标题
        self.assertIsNone(heading_level("1. examples 文件夹"))
        self.assertIsNone(heading_level("5. 添加 LVGL 源码"))


class LooksLikeCodeTest(unittest.TestCase):
    """C 代码启发式识别（unstructured 不产出 Code 类别，代码被识别成普通文本）。"""

    def test_preprocessor_is_code(self) -> None:
        self.assertTrue(looks_like_code('#include "lvgl.h"'))
        self.assertTrue(looks_like_code("#define USE_SRAM 0"))

    def test_function_definition_is_code(self) -> None:
        self.assertTrue(
            looks_like_code(
                "void HAL_TIM_PeriodElapsedCallback(TIM_HandleTypeDef *htim) { lv_tick_inc(1); }"
            )
        )

    def test_single_declaration_is_code(self) -> None:
        self.assertTrue(looks_like_code("static lv_disp_draw_buf_t draw_buf;"))
        self.assertTrue(looks_like_code("uint8_t buf[1024];"))

    def test_chinese_prose_is_not_code(self) -> None:
        self.assertFalse(
            looks_like_code("LVGL 是一个轻量级的嵌入式图形库，用于构建用户界面。")
        )
        # 中文说明里提到 #if 指令，不应误判为代码
        self.assertFalse(looks_like_code("将 4 个文件中的宏定义 #if 0 修改成 #if 1"))


class ElementsToBlocksTest(unittest.TestCase):
    def test_title_sets_heading_prefix(self) -> None:
        blocks = elements_to_blocks(
            [
                _el("Title", "第一章 概述", depth=1),
                _el("NarrativeText", "这是正文第一段。"),
                _el("NarrativeText", "这是正文第二段。"),
            ]
        )
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0].block_type, "text")
        self.assertTrue(blocks[0].text.startswith("第一章 概述\n"))
        self.assertIn("这是正文第一段。", blocks[0].text)
        self.assertIn("这是正文第二段。", blocks[0].text)

    def test_deep_title_treated_as_body_text(self) -> None:
        # category_depth > 2 的三级标题当正文，不设 heading 边界
        blocks = elements_to_blocks([_el("Title", "1.1.1 小节", depth=3)])
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0].block_type, "text")
        self.assertEqual(blocks[0].text, "1.1.1 小节")

    def test_table_is_atomic_block(self) -> None:
        blocks = elements_to_blocks(
            [
                _el("NarrativeText", "正文。"),
                _el("Table", "表内容", eid="t1"),
                _el("NarrativeText", "后续正文。"),
            ]
        )
        self.assertEqual([b.block_type for b in blocks], ["text", "table", "text"])
        self.assertEqual(blocks[1].anchor_id, "t1")
        self.assertEqual(blocks[1].text, "表内容")

    def test_code_is_atomic_block(self) -> None:
        blocks = elements_to_blocks([_el("CodeBlock", "def f():\n    pass", eid="c1")])
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0].block_type, "code")
        self.assertEqual(blocks[0].anchor_id, "c1")

    def test_image_has_empty_text(self) -> None:
        # 图片无 OCR：占位文本清空，仅记 anchor_id 供资产关联
        blocks = elements_to_blocks([_el("Image", "图 1-1", eid="i1")])
        self.assertEqual(blocks[0].block_type, "image")
        self.assertEqual(blocks[0].text, "")
        self.assertEqual(blocks[0].anchor_id, "i1")

    def test_points_converted_to_bbox(self) -> None:
        blocks = elements_to_blocks([_el("NarrativeText", "文本", points=[[0, 0], [10, 20]])])
        self.assertEqual(blocks[0].bbox, (0.0, 0.0, 10.0, 20.0))

    def test_blank_text_skipped(self) -> None:
        blocks = elements_to_blocks(
            [_el("NarrativeText", ""), _el("NarrativeText", "有效文本")]
        )
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0].text, "有效文本")

    def test_narrative_with_code_reclassified_as_code_block(self) -> None:
        # unstructured 把 C 代码识别成 NarrativeText，adapter 应重归类为 code 原子块
        blocks = elements_to_blocks(
            [
                _el("NarrativeText", "正文。"),
                _el("NarrativeText", '#include "lvgl.h"', eid="c1"),
            ]
        )
        self.assertEqual([b.block_type for b in blocks], ["text", "code"])
        self.assertEqual(blocks[1].anchor_id, "c1")

    def test_figure_caption_title_treated_as_body(self) -> None:
        # 伪标题「图 2.3.3 ...」当正文，不设 heading 边界
        blocks = elements_to_blocks(
            [
                _el("Title", "第一章 概述"),
                _el("Title", "图 2.3.3 打开 C99 模式"),
                _el("NarrativeText", "正文。"),
            ]
        )
        self.assertEqual(len(blocks), 1)
        self.assertTrue(blocks[0].text.startswith("第一章 概述\n"))
        self.assertIn("图 2.3.3 打开 C99 模式", blocks[0].text)


if __name__ == "__main__":
    unittest.main()
