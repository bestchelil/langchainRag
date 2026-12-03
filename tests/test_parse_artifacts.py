import hashlib
import json

from backend.app.services.parse_artifacts import save_parse_artifact
from backend.app.services.weknora_reader import ParsedDocument, ParsedImage, SourceSpan


def test_snapshot_preserves_raw_markdown_sources_and_bytes(tmp_path):
    parsed = ParsedDocument(
        "中文😀 ![](../../escape.png)", {"engine": "builtin"},
        (SourceSpan(0, 3, '{"type":"pdf","page":1}'),),
        (ParsedImage("../../escape.png", "../../escape.png", "image/png", "", b"image"),),
    )
    run = save_parse_artifact(tmp_path, parsed, engine="builtin")
    manifest = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
    assert (run / "document.md").read_text(encoding="utf-8") == parsed.markdown
    assert manifest["offset_unit"] == "unicode_code_point"
    assert manifest["sources"][0]["end"] == 3
    assert manifest["image_reference_indices"] == {"../../escape.png": 0}
    image = manifest["images"][0]
    assert image["filename"] == "../../escape.png"
    assert image["local_file"] == "image-000000.bin"
    assert (run / image["local_file"]).read_bytes() == b"image"
    assert image["sha256"] == hashlib.sha256(b"image").hexdigest()
    assert not (tmp_path / "escape.png").exists()
    assert not (run / "manifest.pending").exists()


def test_runs_never_overwrite_and_remote_images_are_not_fetched(tmp_path):
    parsed = ParsedDocument("text", {}, (), (
        ParsedImage("page", "page", "image/png", "https://invalid.example/image", b""),
    ))
    first = save_parse_artifact(tmp_path, parsed, engine="builtin")
    second = save_parse_artifact(tmp_path, parsed, engine="builtin")
    assert first != second
    manifest = json.loads((first / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["images"][0]["local_file"] is None
    assert manifest["images"][0]["sha256"] is None
    assert len(list(first.iterdir())) == 2
