import pytest

from backend.app.services.parse_artifacts import save_parse_artifact
from backend.app.services.weknora_reader import ParsedDocument
from backend.scripts.align_weknora_tables import load_snapshot


def test_snapshot_loader_checks_hash_before_alignment(tmp_path):
    run = save_parse_artifact(tmp_path, ParsedDocument("原文\n", {}, (), ()), engine="builtin")
    manifest, text = load_snapshot(run)
    assert text == "原文\n"
    assert manifest["engine"] == "builtin"
    (run / "document.md").write_text("changed", encoding="utf-8")
    with pytest.raises(ValueError, match="checksum"):
        load_snapshot(run)
