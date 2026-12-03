import asyncio

import pytest

from backend.app.services.parse_vision import transcribe_images
from backend.app.services.weknora_reader import ParsedDocument, ParsedImage


def test_sends_multimodal_payload_without_changing_raw_markdown():
    parsed = ParsedDocument("![](page.png)", {}, (), (
        ParsedImage("page.png", "page.png", "image/png", "", b"png"),
    ))
    calls = []

    async def invoke(content):
        calls.append(content)
        return "recognized text"

    results = asyncio.run(transcribe_images(parsed, invoke=invoke))
    assert results[0].original_ref == "page.png"
    assert results[0].text == "recognized text"
    assert calls[0][1]["image_url"]["url"] == "data:image/png;base64,cG5n"
    assert parsed.markdown == "![](page.png)"


@pytest.mark.parametrize("image", [
    ParsedImage("x", "x", "image/png", "https://example/image", b""),
    ParsedImage("x", "x", "image/svg+xml", "", b"svg"),
    ParsedImage("x", "x", "image/png", "", b"x" * 11),
])
def test_all_images_preflight_before_model_calls(image):
    calls = []

    async def invoke(content):
        calls.append(content)
        return "text"

    good = ParsedImage("ok", "ok", "image/png", "", b"png")
    with pytest.raises(ValueError):
        asyncio.run(transcribe_images(
            ParsedDocument("", {}, (), (good, image)), invoke=invoke, max_image_bytes=10,
        ))
    assert calls == []


def test_empty_model_result_fails():
    async def invoke(content):
        return " "

    with pytest.raises(ValueError, match="empty"):
        asyncio.run(transcribe_images(ParsedDocument("", {}, (), (
            ParsedImage("x", "x", "image/jpeg", "", b"jpeg"),
        )), invoke=invoke))
