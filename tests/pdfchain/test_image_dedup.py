# -*- coding: utf-8 -*-
"""图片去重 / 页眉页脚过滤 的单元测试。"""
import os
import shutil
import tempfile
import unittest

from backend.pdfchain.models.document import ElementData
from backend.pdfchain.services.image_dedup import deduplicate_images


def _img(path: str, element_id: str, page: int, content: bytes) -> ElementData:
    with open(path, "wb") as f:
        f.write(content)
    return ElementData(
        element_id=element_id,
        original_element_id=None,
        category="Image",
        text="",
        page_number=page,
        coordinates=None,
        image_path=path,
        metadata={},
    )


class TestDeduplicateImages(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_filter_repeating_header(self):
        # 相同内容出现在全部 3 页 -> 视为页眉/页脚图，整组移除并删文件
        paths = [os.path.join(self.tmp, f"h{i}.jpg") for i in range(3)]
        els = [_img(p, f"element_{i + 1:06d}", i + 1, b"header") for i, p in enumerate(paths)]
        els.insert(0, ElementData(
            element_id="element_000000", original_element_id=None,
            category="NarrativeText", text="正文", page_number=1, metadata={},
        ))
        result, stats = deduplicate_images(els, page_count=3)
        self.assertEqual(stats["removed_repeating_elements"], 3)
        self.assertEqual([e.category for e in result], ["NarrativeText"])
        self.assertFalse(any(os.path.exists(p) for p in paths))

    def test_dedup_keeps_first(self):
        # 相同内容出现在 2/5 页（< 0.9）-> 不去除，但去重：第二个复用第一个
        p1 = os.path.join(self.tmp, "a.jpg")
        p2 = os.path.join(self.tmp, "b.jpg")
        els = [_img(p1, "element_000001", 1, b"same"),
               _img(p2, "element_000002", 2, b"same")]
        result, stats = deduplicate_images(els, page_count=5)
        self.assertEqual(stats["deduped_elements"], 1)
        self.assertEqual(len(result), 2)
        self.assertEqual(result[0].image_path, result[1].image_path)
        self.assertTrue(os.path.exists(result[0].image_path))
        self.assertFalse(os.path.exists(p2))

    def test_unique_images_kept(self):
        # 唯一图片不去重也不移除
        p1 = os.path.join(self.tmp, "u1.jpg")
        p2 = os.path.join(self.tmp, "u2.jpg")
        els = [_img(p1, "element_000001", 1, b"one"),
               _img(p2, "element_000002", 2, b"two")]
        result, stats = deduplicate_images(els, page_count=5)
        self.assertEqual(len(result), 2)
        self.assertEqual(stats["deduped_elements"], 0)
        self.assertEqual(stats["removed_repeating_elements"], 0)


if __name__ == "__main__":
    unittest.main()
