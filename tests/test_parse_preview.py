import json

import pytest

from backend.app.services.parse_artifacts import save_parse_artifact
from backend.app.services.weknora_reader import ParsedDocument, ParsedImage, SourceSpan
from backend.scripts.preview_weknora_artifact import build_preview


def test_preview_changes_only_copy_and_checks_sources(tmp_path):
    parsed = ParsedDocument("中文😀 ![](images/a.jpg)", {}, (
        SourceSpan(0, 3, '{"type":"pdf","page":1}'),
    ), (ParsedImage("a.jpg", "images/a.jpg", "image/jpeg", "", b"jpeg"),))
    run = save_parse_artifact(tmp_path, parsed, engine="builtin")
    report = build_preview(run)
    assert report["source_pages"] == [1]
    assert report["references_replaced"] == 1
    assert (run / "document.md").read_text(encoding="utf-8") == parsed.markdown
    preview = (run / "preview/preview.md").read_text(encoding="utf-8")
    assert "](image-000000.jpg)" in preview
    assert (run / "preview/image-000000.jpg").read_bytes() == b"jpeg"
    assert json.loads((run / "preview/validation.json").read_text())["raw_checksums_verified"]


def test_corrupt_snapshot_is_rejected(tmp_path):
    run = save_parse_artifact(tmp_path, ParsedDocument("text", {}, (), ()), engine="builtin")
    (run / "document.md").write_text("tampered", encoding="utf-8")
    with pytest.raises(ValueError, match="checksum"):
        build_preview(run)
    assert not (run / "preview").exists()
