# -*- coding: utf-8 -*-
"""serialize_element / _json_safe / _extract_coordinates 测试（unittest 版）。"""
from __future__ import annotations

import unittest
from pathlib import Path
from typing import Any

from backend.pdfchain.services.serialization import (
    _extract_coordinates,
    _extract_metadata,
    _json_safe,
    serialize_element,
)


class FakeCoords:
    def to_dict(self) -> dict:
        return {"points": [[0.0, 0.0], [100.0, 50.0]], "system": "PixelSpace"}


class FakeMeta:
    def __init__(self, **kwargs: Any):
        self.category_depth = kwargs.get("category_depth")
        self.coordinates = kwargs.get("coordinates")
        self.page_number = kwargs.get("page_number")
        self.text_as_html = kwargs.get("text_as_html")
        self.image_path = kwargs.get("image_path")

    def to_dict(self) -> dict:
        out: dict = {}
        if self.page_number is not None:
            out["page_number"] = self.page_number
        if self.category_depth is not None:
            out["category_depth"] = self.category_depth
        return out


class FakeElement:
    def __init__(self, category: str, text: str, metadata: Any, eid: str | None = None):
        self.category = category
        self.text = text
        self.metadata = metadata
        self._id = eid

    @property
    def id(self):
        return self._id


class JsonSafeTests(unittest.TestCase):
    def test_basic_values(self):
        self.assertIsNone(_json_safe(None))
        self.assertEqual(_json_safe(1), 1)
        self.assertEqual(_json_safe("x"), "x")
        self.assertEqual(_json_safe([1, "a"]), [1, "a"])
        self.assertEqual(_json_safe({"k": [1, {"n": None}]}), {"k": [1, {"n": None}]})

    def test_set_and_path(self):
        self.assertEqual(_json_safe({1, 2}), [1, 2])
        result = _json_safe(Path("a/b"))
        self.assertIn(result, ("a\\b", "a/b"))


class CoordinatesTests(unittest.TestCase):
    def test_from_to_dict(self):
        meta = FakeMeta(coordinates=FakeCoords())
        self.assertEqual(
            _extract_coordinates(meta),
            {"points": [[0.0, 0.0], [100.0, 50.0]], "system": "PixelSpace"},
        )

    def test_none(self):
        self.assertIsNone(_extract_coordinates(FakeMeta()))


class MetadataTests(unittest.TestCase):
    def test_none(self):
        self.assertEqual(_extract_metadata(None), {})

    def test_to_dict(self):
        meta = FakeMeta(page_number=2, category_depth=1)
        self.assertEqual(_extract_metadata(meta), {"page_number": 2, "category_depth": 1})


class SerializeElementTests(unittest.TestCase):
    def test_basic(self):
        meta = FakeMeta(page_number=3, category_depth=0, coordinates=FakeCoords())
        el = FakeElement("Title", "Hello", meta, eid="abc-123")
        data = serialize_element(5, el)

        self.assertEqual(data.element_id, "element_000005")
        self.assertEqual(data.original_element_id, "abc-123")
        self.assertEqual(data.category, "Title")
        self.assertEqual(data.text, "Hello")
        self.assertEqual(data.page_number, 3)
        self.assertEqual(data.category_depth, 0)
        self.assertEqual(data.coordinates["system"], "PixelSpace")
        self.assertIsNone(data.text_as_html)

    def test_table(self):
        meta = FakeMeta(
            page_number=1,
            coordinates=FakeCoords(),
            text_as_html="<table><tr><td>a</td></tr></table>",
        )
        el = FakeElement("Table", "a", meta, eid="t-1")
        data = serialize_element(0, el)
        self.assertEqual(data.category, "Table")
        self.assertTrue(data.text_as_html.startswith("<table>"))
        self.assertEqual(data.element_id, "element_000000")

    def test_image_path(self):
        meta = FakeMeta(image_path="out/img/fig1.png")
        el = FakeElement("Image", "", meta, eid="i-1")
        data = serialize_element(1, el)
        self.assertEqual(data.image_path, "out/img/fig1.png")

    def test_missing_metadata_does_not_raise(self):
        """元数据缺失不能导致整份丢失（文档异常原则）。"""
        el = FakeElement("UncategorizedText", "x", None)
        data = serialize_element(2, el)
        self.assertEqual(data.text, "x")
        self.assertIsNone(data.page_number)
        self.assertEqual(data.metadata, {})
        self.assertIsNone(data.coordinates)


if __name__ == "__main__":
    unittest.main()
