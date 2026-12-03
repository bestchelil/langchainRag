# -*- coding: utf-8 -*-
"""测试表格 OCR 纠正：用假 OCR 引擎验证裁剪、文本替换与元数据标记。"""
import os
import shutil
import unittest

from backend.pdfchain.models.document import ElementData
from backend.pdfchain.services.table_ocr import correct_table_text

try:
    import cv2  # noqa: F401
    import numpy  # noqa: F401
    import pymupdf  # noqa: F401

    _HAVE_OCR_DEPS = True
except ImportError:
    _HAVE_OCR_DEPS = False

TMP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_tmp_table_ocr")


def _make_pdf(path, width=595, height=842):
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page(width=width, height=height)
    page.insert_text((100, 200), "hello table")
    doc.save(str(path))
    doc.close()


def _fake_ocr(result):
    def _ocr(img):
        return result, [0.0, 0.0, 0.0]

    return _ocr


@unittest.skipUnless(_HAVE_OCR_DEPS, "需要 opencv-python / numpy / pymupdf（langchainRag 环境缺 cv2 时跳过）")
class TestCorrectTableText(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.makedirs(TMP, exist_ok=True)
        cls.pdf = os.path.join(TMP, "t.pdf")
        _make_pdf(cls.pdf)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(TMP, ignore_errors=True)

    def _table(self, **kw):
        base = dict(
            element_id="element_000001",
            category="Table",
            text="old",
            page_number=1,
            coordinates={
                "points": [[50, 50], [200, 50], [200, 100], [50, 100]],
                "system": "PixelSpace",
                "layout_width": 595,
                "layout_height": 842,
            },
        )
        base.update(kw)
        return ElementData(**base)

    def test_corrects_text_and_sets_metadata(self):
        el = self._table()
        fake = _fake_ocr([[[[0, 0], [0, 0], [0, 0], [0, 0]], "修正文本", "0.99"]])
        elements, stats = correct_table_text([el], self.pdf, ocr_engine=fake, dpi=72, padding=0)
        self.assertEqual(stats["tables"], 1)
        self.assertEqual(stats["corrected"], 1)
        self.assertEqual(stats["skipped"], 0)
        self.assertEqual(el.text, "修正文本")
        self.assertEqual(el.metadata["ocr_engine"], "rapidocr_ppocrv3")
        self.assertIs(el.metadata["ocr_corrected"], True)

    def test_corrects_html_with_table_engine(self):
        el = self._table(text_as_html="<table><tr><td>旧</td></tr></table>")

        class _FakeTable:
            def __call__(self, img, ocr_results=None):
                self.last_ocr = ocr_results
                self.last_img = img
                return type("R", (), {"pred_htmls": ["<table><tr><td>新</td></tr></table>"]})()

        ft = _FakeTable()
        fake = _fake_ocr([[[[0, 0], [10, 0], [10, 10], [0, 10]], "新", "0.9"]])
        elements, stats = correct_table_text(
            [el], self.pdf, ocr_engine=fake, table_engine=ft, dpi=72, padding=0
        )
        self.assertEqual(stats["html_corrected"], 1)
        self.assertEqual(el.text_as_html, "<table><tr><td>新</td></tr></table>")
        self.assertEqual(el.metadata["table_html_engine"], "rapidtable_slanet_zh")
        self.assertIs(el.metadata["table_html_corrected"], True)
        # 传入的 OCR 结果格式：[(boxes(N,4,2), texts(tuple), scores(tuple))]
        boxes, texts, scores = ft.last_ocr[0]
        self.assertEqual(boxes.shape, (1, 4, 2))
        self.assertEqual(texts, ("新",))
        self.assertEqual(scores, (0.9,))

    def test_skips_when_no_points(self):
        el = self._table(coordinates={"system": "PixelSpace", "layout_width": 595, "layout_height": 842})
        elements, stats = correct_table_text([el], self.pdf, ocr_engine=_fake_ocr(None), dpi=72)
        self.assertEqual(stats["skipped"], 1)
        self.assertEqual(el.text, "old")
        self.assertNotIn("ocr_engine", el.metadata)

    def test_skips_non_table(self):
        el = self._table(category="NarrativeText")
        elements, stats = correct_table_text([el], self.pdf, ocr_engine=_fake_ocr(None), dpi=72)
        self.assertEqual(stats["tables"], 0)
        self.assertEqual(el.text, "old")


if __name__ == "__main__":
    unittest.main()
