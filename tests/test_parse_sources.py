import pytest

from backend.app.services.parse_sources import image_reference_map, locate_slice
from backend.app.services.weknora_reader import ParsedDocument, ParsedImage, SourceSpan


def test_code_point_intersections_preserve_multiple_pages():
    one = '{"type":"pdf","page":1}'
    two = '{"type":"pdf","page":2}'
    parsed = ParsedDocument("中文😀abc", {}, (
        SourceSpan(0, 3, one), SourceSpan(3, 6, two), SourceSpan(0, 3, one),
    ), ())
    located = locate_slice(parsed, 2, 4)
    assert located.text == "😀a"
    assert [item["page"] for item in located.locators] == [1, 2]
    assert locate_slice(parsed, 3, 4).locators == ({"type": "pdf", "page": 2},)
    with pytest.raises(ValueError):
        locate_slice(parsed, 0, 20)


def test_unlocated_text_does_not_invent_page():
    assert locate_slice(ParsedDocument("text", {}, (), ()), 0, 4).locators == ()


def test_exact_image_refs_do_not_collapse_same_basename():
    parsed = ParsedDocument("", {}, (), (
        ParsedImage("page.png", "a/page.png", "image/png", "", b"a"),
        ParsedImage("page.png", "b/page.png", "image/png", "", b"b"),
    ))
    assert image_reference_map(parsed) == {"a/page.png": 0, "b/page.png": 1}


def test_conflicting_ref_is_rejected_and_identical_duplicates_are_stable():
    image = ParsedImage("page.png", "page.png", "image/png", "", b"a")
    assert image_reference_map(ParsedDocument("", {}, (), (image, image))) == {"page.png": 0}
    other = ParsedImage("page.png", "page.png", "image/png", "", b"b")
    with pytest.raises(ValueError, match="ambiguous"):
        image_reference_map(ParsedDocument("", {}, (), (image, other)))
