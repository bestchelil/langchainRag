from types import SimpleNamespace as NS

import pytest

from backend.app.services.weknora_reader import ParseResponseError, decode_read_stream


class Frame:
    def __init__(self, kind, value=None):
        self.kind = kind
        setattr(self, kind or "empty", value)

    def WhichOneof(self, name):
        assert name == "payload"
        return self.kind


def meta(**changes):
    values = dict(markdown_content="中文😀正文", metadata={"engine": "builtin"},
                  source_blocks=[], image_count=0, error="")
    values.update(changes)
    return Frame("meta", NS(**values))


def image():
    return Frame("image", NS(filename="page.png", original_ref="page.png",
                             mime_type="image/png", storage_key="", image_data=b"png"))


def test_preserves_unicode_offsets_and_image_bytes():
    locator = '{"type":"pdf","page":1,"bbox":[0,0,1,1]}'
    result = decode_read_stream([
        meta(source_blocks=[NS(start=2, end=3, locator_json=locator)], image_count=1), image(),
    ])
    assert result.markdown[2:3] == "😀"
    assert result.sources[0].locator_json == locator
    assert result.images[0].data == b"png"
    assert result.metadata == {"engine": "builtin"}


@pytest.mark.parametrize("frames", [
    [], [image()], [meta(), meta()], [Frame(None)],
    [meta(error="secret upstream URL")],
    [meta(markdown_content="  ")],
    [meta(source_blocks=[NS(start=0, end=99, locator_json='{"type":"pdf"}')])],
    [meta(source_blocks=[NS(start=0, end=1, locator_json="bad")])],
    [meta(source_blocks=[NS(start=0, end=1, locator_json="[]")])],
    [meta(), Frame("image", NS(filename="x", original_ref="x", mime_type="",
                               storage_key="", image_data=b""))],
])
def test_rejects_invalid_or_incomplete_stream(frames):
    with pytest.raises(ParseResponseError):
        decode_read_stream(frames)


def test_transport_failure_does_not_return_partial_result():
    def broken():
        yield meta()
        raise ConnectionError("disconnected")

    with pytest.raises(ConnectionError):
        decode_read_stream(broken())


def test_response_limits_reject_excess_content():
    with pytest.raises(ParseResponseError, match="markdown exceeds"):
        decode_read_stream([meta()], max_markdown_bytes=1)
    with pytest.raises(ParseResponseError, match="image response"):
        decode_read_stream([meta(), image(), image()], max_image_count=1)
    with pytest.raises(ParseResponseError, match="image response"):
        decode_read_stream([meta(), image()], max_image_bytes=2)
    span = NS(start=0, end=1, locator_json='{"type":"pdf"}')
    with pytest.raises(ParseResponseError, match="block count"):
        decode_read_stream([meta(source_blocks=[span, span])], max_source_blocks=1)
    with pytest.raises(ParseResponseError, match="locator exceeds"):
        decode_read_stream([meta(source_blocks=[span])], max_locator_bytes=2)
    with pytest.raises(ParseResponseError, match="metadata exceeds"):
        decode_read_stream([meta(metadata={"name": "long"})], max_metadata_bytes=2)
    with pytest.raises(ParseResponseError, match="image reference exceeds"):
        decode_read_stream([meta(), image()], max_image_ref_bytes=2)


def test_best_effort_image_count_and_image_only_document_are_allowed():
    assert len(decode_read_stream([meta(markdown_content="", image_count=9), image()]).images) == 1
