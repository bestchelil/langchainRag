"""Pure graph tests, including a checked-in LVGL analysis bundle (no PDF render)."""

import json
import unittest
from dataclasses import asdict
from pathlib import Path

from backend.app.services.pdf_document_model import build_document_graph
from backend.app.services.structured_bundle import load_structured_bundle
from backend.app.services.structured_chunker import Locator, StructuredBlock

SAMPLE = Path(__file__).resolve().parents[1] / "pdf_analysis" / "acceptance" / "bundle"


def block(key, text, y, *, kind="prose", page=1, x0=10, x1=90, **attrs):
    bbox = (x0, y, x1, y + 10)
    source = Locator(page, bbox) if kind == "image" else Locator(page, bbox, 0, len(text))
    return StructuredBlock(key, kind, text, (), (source,), attrs)


def graph(*blocks):
    return build_document_graph(blocks, document_key="fixture")


class GraphTest(unittest.TestCase):
    def test_stable_ids_namespace_and_location_remapping(self):
        first = block("element:5", "This is a fragment without punctuation", 10)
        second = block("element:6", "followed by its continued prose.", 25)
        intro = block("element:0", "Unrelated.", 0)
        result = graph(first, second)
        (atom,) = result.atoms
        self.assertEqual(atom.flags, ("merged_fragment",))
        self.assertEqual(
            [atom.text[loc.start : loc.end] for loc in atom.sources], [first.text, second.text]
        )
        self.assertEqual(atom.atom_id, graph(intro, first, second).atoms[-1].atom_id)
        self.assertNotEqual(
            atom.atom_id,
            build_document_graph((first, second), document_key="other").atoms[0].atom_id,
        )
        self.assertEqual(atom.section_key, "§front")
        self.assertTrue(atom.title_path)

    def test_decor_suppression_requires_repeated_banners_or_manifest_flag(self):
        banners = [block(f"band{p}", "Running title", 20, page=p, role="banner") for p in (1, 2, 3)]
        unusual = block("band4", "Running title", 72, page=4, role="banner")
        image = block("decor-asset", "[Image]", 5, kind="image", repeating_decor=True)
        result = graph(image, *banners, unusual)
        self.assertEqual([a.kind for a in result.atoms], ["decor"] * 4 + ["prose"])
        self.assertEqual(
            [a.sources for a in result.atoms], [b.sources for b in (image, *banners, unusual)]
        )

    def test_cross_page_requires_known_margins_and_same_section(self):
        plain = block("first", "This sentence continues at the page edge", 720)
        a = block("first", plain.text, 720, page_height=790)
        b = block("next", "with its second part on the next page.", 80, page=2)
        self.assertEqual(len(graph(plain, b).atoms), 2)
        merged = graph(a, b)
        (seam,) = [e for e in merged.edges if e.kind == "cross_page_continuation"]
        self.assertEqual((seam.evidence["from_page"], seam.evidence["to_page"]), (1, 2))
        self.assertEqual(seam.evidence["to_source"]["start"], merged.atoms[0].sources[1].start)
        next_section = block("heading", "1. New section", 75, page=2, role="heading", level=1)
        result = graph(a, next_section, b)
        self.assertFalse(any(e.kind == "cross_page_continuation" for e in result.edges))
        ids = {atom.atom_id: atom.section_key for atom in result.atoms}
        self.assertTrue(
            all(ids[e.source_id] == ids[e.target_id] for e in result.edges if e.kind == "next_to")
        )

    def test_heading_blocks_cross_section_caption_and_backref(self):
        a = block("a", "1.1 First", 0, role="heading", level=2)
        image = block("asset", "[Image]", 11, kind="image")
        b = block("b", "1.2 Second", 21, role="heading", level=2)
        caption = block("cap", "图1.1 A", 30, kind="caption")
        back = block("back", "上图中出现说明。", 43)
        result = graph(a, image, b, caption, back)
        self.assertFalse(
            {"caption_of", "back_ref_to", "lead_in_of"} & {e.kind for e in result.edges}
        )
        self.assertIn("caption_missing", result.atoms[1].flags)

    def test_two_plausible_images_and_duplicate_numbers_do_not_guess(self):
        image = block("one", "[Image]", 0, kind="image", x1=60)
        other = block("two", "[Image]", 0, kind="image", x0=35)
        cap = block("c", "图2.2.11 first", 13, kind="caption", x0=40, x1=50)
        result = graph(image, other, cap)
        self.assertFalse(any(e.kind == "caption_of" for e in result.edges))
        self.assertIn("ambiguous_caption", result.atoms[-1].flags)
        independent = block("three", "[Image]", 120, kind="image")
        cap2 = block("d", "图2.2.11 second", 133, kind="caption")
        ref = block("ref", "详情见图2.2.11 所示。", 155)
        result = graph(image, cap, independent, cap2, ref)
        self.assertEqual(sum(e.kind == "caption_of" for e in result.edges), 2)
        self.assertFalse(any(e.kind == "number_ref_to" for e in result.edges))
        self.assertIn("ambiguous_number_ref", result.atoms[-1].flags)
        self.assertTrue(
            all("duplicate_number" in a.flags for a in result.atoms if a.kind == "figure")
        )

    def test_caption_text_cannot_override_conflicting_table_geometry(self):
        caption = block("caption", "表1.2 Example", 13, kind="caption")
        table = block(
            "table",
            "Name | Detail",
            0,
            kind="table",
            artifact_caption=caption.text,
            caption_source={"page": 1, "bbox": [10, 15, 90, 25]},
        )
        result = graph(table, caption)
        self.assertFalse(any(e.kind == "caption_of" for e in result.edges))
        self.assertFalse(result.atoms[-1].attrs.get("bound"))


@unittest.skipUnless(
    (SAMPLE / "elements.json").is_file(), "Checked-in LVGL acceptance bundle unavailable"
)
class LvglGraphTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.blocks = load_structured_bundle(SAMPLE, preserve_captions=True)
        cls.graph = graph(*cls.blocks)

    def test_v1_default_keeps_caption_merge(self):
        v1_table = next(b for b in load_structured_bundle(SAMPLE) if b.key == "table:T06")
        v2_table = next(b for b in self.blocks if b.key == "table:T06")
        self.assertEqual((len(v1_table.units), len(v2_table.units)), (24, 23))
        self.assertEqual([s.page for s in v2_table.sources], [25, 26])
        self.assertTrue(v1_table.text.endswith(v1_table.metadata["caption"]))
        self.assertTrue(
            any(b.kind == "caption" and b.text == v1_table.metadata["caption"] for b in self.blocks)
        )

    def test_hierarchy_and_contents_have_auditable_sources(self):
        self.assertEqual(len(self.graph.sections), 22)
        self.assertTrue(all(a.section_key and a.title_path for a in self.graph.atoms))
        self.assertEqual(
            [(t.sources[0].page, len(t.sources)) for t in self.graph.atoms if t.kind == "toc"],
            [(4, 21), (5, 6), (16, 7)],
        )
        title = next(a for a in self.graph.atoms if a.text == "2. 内存设置")
        raw = next(b for b in self.blocks if b.key == title.attrs["block_key"])
        lo, hi = title.attrs["source_char_span"]
        self.assertEqual(raw.text[lo:hi], title.text)
        self.assertEqual(title.kind, "listitem")
        self.assertEqual((title.sources[0].start, title.sources[0].end), (0, len(title.text)))
        json.dumps([asdict(edge) for edge in self.graph.edges], allow_nan=False)

    def test_p25_synthetic_cites_extracted_labels_not_a_visual_asset(self):
        (target,) = [a for a in self.graph.atoms if a.attrs.get("source") == "synthetic"]
        self.assertEqual(target.attrs["number"], "2.3.3.1")
        self.assertEqual(target.attrs["figure_text"], ("X", "Y", "旋转后显示", "原始显示"))
        self.assertFalse(target.attrs.get("file"))
        incoming = [e for e in self.graph.edges if e.target_id == target.atom_id]
        self.assertEqual(
            {e.kind for e in incoming}, {"lead_in_of", "caption_of", "figure_text_of", "next_to"}
        )
        self.assertTrue(all(loc.page == 25 for loc in target.sources))
        self.assertEqual(
            [target.text[loc.start : loc.end] for loc in target.sources[1:]],
            list(target.attrs["figure_text"]),
        )
        self.assertEqual(sum(e.kind == "figure_text_of" for e in incoming), 4)

    def test_table_and_code_keep_cross_page_anchors(self):
        table = next(a for a in self.graph.atoms if a.attrs.get("id") == "T06")
        edges = [e for e in self.graph.edges if e.target_id == table.atom_id]
        (seam,) = [e for e in edges if e.kind == "continues"]
        self.assertEqual((seam.evidence["from_page"], seam.evidence["to_page"]), (25, 26))
        (cap,) = [e for e in edges if e.kind == "caption_of"]
        self.assertEqual(cap.evidence["rule"], "table_caption_source")
        self.assertEqual(len(table.units), 23)
        self.assertEqual(
            sum(a.kind == "code" and bool(a.attrs.get("continuity_id")) for a in self.graph.atoms),
            7,
        )
        self.assertEqual(sum(e.kind == "number_ref_to" for e in self.graph.edges), 2)
