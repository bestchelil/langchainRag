"""Load the real LVGL output and exercise malformed/ambiguous sidecars."""

import json
import shutil
import unittest
from uuid import uuid4
from collections import Counter
from pathlib import Path

from backend.app.services.structured_bundle import load_structured_bundle


SAMPLE = Path(__file__).resolve().parents[1] / "pdf_analysis" / "out"
ARTIFACTS = ("elements.json", "tables.normalized.json", "images.json", "code_continuity.json")


@unittest.skipUnless(all((SAMPLE / name).is_file() for name in ARTIFACTS), "LVGL artifacts unavailable")
class LvglBundleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.blocks = load_structured_bundle(SAMPLE)

    def test_types_and_reading_order(self):
        self.assertEqual(Counter(block.kind for block in self.blocks), {
            "prose": 217, "code": 23, "table": 17, "image": 26, "caption": 1,
        })
        anchors = [(block.sources[0].page, block.sources[0].bbox[1]) for block in self.blocks]
        self.assertEqual(anchors, sorted(anchors))
        self.assertEqual(len({block.key for block in self.blocks}), len(self.blocks))
        self.assertEqual(next(b.text for b in self.blocks if b.kind == "caption"), "图2.3.3.1 X 与Y 轴调转")

    def test_t06_normalized_rows_and_citations(self):
        table = next(b for b in self.blocks if b.key == "table:T06")
        self.assertEqual(table.title_path[-1], "2.3.4 显示接口API 函数")
        rows = table.metadata["rows"]
        self.assertEqual(Counter(r["role"] for r in rows), {"header": 1, "data": 19, "group": 3})
        self.assertEqual([rows[i]["cells"][0] for i in (13, 14)], ["lv_disp_get_offset_x()", "lv_disp_get_offset_y()"])
        self.assertEqual([r["col_spans"] for r in rows if r["role"] == "group"], [[2], [2], [2]])
        self.assertEqual(len(table.units), 24)  # 23 physical rows + caption
        self.assertEqual(table.text.count("函数 | 描述"), 1)
        self.assertEqual(table.repeat_context, "函数 | 描述")
        first, continuation, caption = table.sources
        self.assertEqual([first.page, continuation.page, caption.page], [25, 26, 26])
        self.assertIn("lv_disp_get_offset_x()", table.text[first.start:first.end])
        self.assertTrue(table.text[continuation.start:continuation.end].startswith("lv_disp_get_offset_y()"))
        self.assertEqual(table.text[caption.start:caption.end], table.metadata["caption"])
        self.assertEqual([table.text[a:b] for (a, b) in table.units[:-1]], [" | ".join(row["cells"]) for row in rows])

    def test_actual_code_locators_reconstruct_exact_text_per_piece(self):
        raw = json.loads((SAMPLE / "code_continuity.json").read_text(encoding="utf-8"))
        by_id = {b.metadata["continuity_id"]: b for b in self.blocks if "continuity_id" in b.metadata}
        self.assertEqual(len(by_id), 7)
        for chain in raw:
            block = by_id[chain["block_id"]]
            self.assertEqual(block.text, chain["text"])
            self.assertEqual([loc.page for loc in block.sources], chain["pages"])
            self.assertEqual("\n".join(block.text[loc.start:loc.end] for loc in block.sources), block.text)
            for loc, part in zip(block.sources, chain["parts"]):
                self.assertEqual((loc.bbox[1], loc.bbox[3]), (part["band_y0"], part["band_y1"]))
                piece = block.text[loc.start:loc.end].split("\n")
                self.assertEqual((piece[0][:100], piece[-1][:100]), (part["first_line"], part["last_line"]))

    def test_actual_images_are_file_refs_not_ocr(self):
        images = [b for b in self.blocks if b.kind == "image"]
        self.assertEqual(sum("caption" in b.metadata for b in images), 22)
        for block in images:
            self.assertTrue((SAMPLE / block.metadata["file"]).is_file())
            self.assertEqual(block.text, block.metadata.get("caption", "[Image]"))


class FixtureBundleTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(__file__).parent / f".bundle-test-{uuid4().hex}"
        self.root.mkdir()
        self.addCleanup(shutil.rmtree, self.root)
        self.elements = {"page_count": 2, "elements": []}
        self.tables = {"tables": []}
        self.images = []
        self.chains = []

    def load(self):
        for name, payload in zip(ARTIFACTS, (self.elements, self.tables, self.images, self.chains)):
            (self.root / name).write_text(json.dumps(payload), encoding="utf-8")
        return load_structured_bundle(self.root)

    def code(self):
        text = "alpha\n\n    beta\ngamma"
        self.elements["elements"] += [{"type": "code", "text": text, "bbox": [10, 50, 100, 30],
                                      "page": 1, "pages": [1, 2], "split_across_pages": True}]
        self.chains += [{"block_id": "fixture", "pages": [1, 2], "n_parts": 2, "n_lines": 3, "text": text,
                         "parts": [
                             {"page": 1, "band_y0": 50, "band_y1": 95, "n_lines": 2,
                              "first_line": "alpha", "last_line": "    beta"},
                             {"page": 2, "band_y0": 10, "band_y1": 30, "n_lines": 1,
                              "first_line": "gamma", "last_line": "gamma"},
                         ]}]

    def test_missing_stale_and_orphan_code_evidence_fail(self):
        self.code()
        self.assertEqual([(loc.start, loc.end) for loc in self.load()[0].sources], [(0, 15), (16, 21)])
        chain = self.chains.pop()
        with self.assertRaisesRegex(ValueError, "missing matching code continuity"):
            self.load()
        self.chains.append(chain)
        chain["parts"][0]["n_lines"] = 1
        with self.assertRaisesRegex(ValueError, "stale code continuity"):
            self.load()
        self.elements["elements"].clear()
        with self.assertRaisesRegex(ValueError, "unmatched code continuity"):
            self.load()

    def test_ambiguous_caption_stays_standalone(self):
        folder = self.root / "images"
        folder.mkdir()
        boxes = [[10, 5, 60, 20], [40, 5, 90, 20]]
        for index, box in enumerate(boxes):
            file = f"images/{index}.png"
            (self.root / file).write_bytes(b"fixture")
            self.images.append({"file": file, "pages": [1], "bboxes": [box]})
            self.elements["elements"].append({"type": "image", "page": 1, "bbox": box, "file": file})
        self.elements["elements"].append({"type": "caption", "text": "图1.1 Sketch", "page": 1, "bbox": [40, 22, 60, 28]})
        self.assertEqual([b.kind for b in self.load()], ["image", "image", "caption"])
        self.elements["elements"].pop(1)
        loaded = self.load()
        self.assertEqual([b.kind for b in loaded], ["image"])
        self.assertEqual(loaded[0].text, "图1.1 Sketch")
        self.assertEqual(len(loaded[0].sources), 2)

    def test_unsafe_image_file_refs(self):
        self.images.append({"file": "images/temporary.png", "pages": [1], "bboxes": [[1, 1, 2, 2]]})
        for name in ("images/../outside.png", "C:/file.png", "images/x.png:ads", "images\\escape.png",
                     "//host/images/file.png", "images/CON.png"):
            with self.subTest(name=name):
                self.images[0]["file"] = name
                with self.assertRaisesRegex(ValueError, "unsafe image file reference"):
                    self.load()
        self.images[0]["file"] = "images/absent.png"
        with self.assertRaisesRegex(ValueError, "missing or outside"):
            self.load()

    def test_normalized_repeat_header_is_not_canonical_content(self):
        def row(page, idx, y, cells, spans):
            return {"page": page, "row": idx, "y0": y, "y1": y + 10, "cells": cells, "col_spans": spans}

        table = {"id": "fixture", "pages": [1, 2], "n_cols": 2, "header": ["Name", "Description"],
                 "bbox_per_page": [{"page": p, "bbox": [10, 10, 100, 30], "n_rows": 2} for p in (1, 2)],
                 "n_rows_total": 4, "rows": [row(1, 0, 10, ["Name", "Description"], [1, 1]),
                                            row(1, 1, 20, ["Group"], [2]),
                                            row(2, 2, 10, ["Name", "Description"], [1, 1]),
                                            row(2, 3, 20, ["value", "detail"], [1, 1])],
                 "continuity": {"continuity": "merged", "cross_page": True, "pages": [1, 2], "row_cut": False,
                                "header_repeated_on_continuation": True,
                                "junction": {"from_page": 1, "to_page": 2, "after_row": 1, "before_row": 2}}}
        self.tables["tables"] = [table]
        block, = self.load()
        self.assertEqual(block.text, "Name | Description\nGroup\nvalue | detail")
        self.assertEqual(len(block.metadata["rows"]), 4)
        page2 = block.sources[1]
        self.assertEqual(block.text[page2.start:page2.end], "value | detail")
        table["continuity"]["header_repeated_on_continuation"] = False
        with self.assertRaisesRegex(ValueError, "stale repeated-header evidence"):
            self.load()

    def test_unresolved_table_region_and_stale_reports_fail(self):
        raw = self.root / "tables.json"
        raw.write_text('{"tables": []}', encoding="utf-8")
        self.elements["elements"].append({"type": "table_region", "page": 2, "bbox": [1, 1, 10, 10]})
        with self.assertRaisesRegex(ValueError, "unresolved table region"):
            self.load()
        self.elements["elements"].clear()
        self.tables["cross_page_pairs_checked"] = [{"from_page": 1, "to_page": 2, "verdict": "needs_merge"}]
        with self.assertRaisesRegex(ValueError, "unresolved table continuity"):
            self.load()
        self.tables["cross_page_pairs_checked"][0]["verdict"] = "merged"
        with self.assertRaisesRegex(ValueError, "stale table continuity"):
            self.load()
