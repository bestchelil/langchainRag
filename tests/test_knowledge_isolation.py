import json

import pytest

from backend.app.services.knowledge_isolation import validate_snapshot
from backend.app.services.parse_artifacts import save_parse_artifact
from backend.app.services.weknora_reader import ParsedDocument


def test_snapshot_validation_and_tampering(tmp_path):
    run = save_parse_artifact(tmp_path, ParsedDocument("测试\n", {}, (), ()), engine="builtin")
    result = validate_snapshot(tmp_path, run.name)
    assert result.markdown == "测试\n"
    assert result.engine == "builtin"
    (run / "document.md").write_text("changed", encoding="utf-8")
    with pytest.raises(ValueError, match="checksum"):
        validate_snapshot(tmp_path, run.name)


@pytest.mark.parametrize("run_id", ["../escape", "x" * 32, "a" * 31, "A" * 32])
def test_rejects_paths_and_invalid_identifiers(tmp_path, run_id):
    with pytest.raises(ValueError, match="identifier"):
        validate_snapshot(tmp_path, run_id)


def test_missing_manifest_and_size_limit_fail_closed(tmp_path):
    run = save_parse_artifact(
        tmp_path, ParsedDocument("some content", {}, (), ()), engine="builtin",
    )
    with pytest.raises(ValueError, match="too large"):
        validate_snapshot(tmp_path, run.name, max_bytes=1)
    (run / "manifest.json").unlink()
    with pytest.raises(ValueError, match="missing"):
        validate_snapshot(tmp_path, run.name)


def test_symlinked_manifest_is_rejected(tmp_path):
    run = save_parse_artifact(tmp_path, ParsedDocument("content", {}, (), ()), engine="builtin")
    manifest = run / "manifest.json"
    original = tmp_path / "original.json"
    original.write_text(manifest.read_text(encoding="utf-8"), encoding="utf-8")
    manifest.unlink()
    try:
        manifest.symlink_to(original)
    except OSError:
        pytest.skip("Creating symlinks is not permitted on this system")
    with pytest.raises(ValueError, match="symlinks"):
        validate_snapshot(tmp_path, run.name)


def test_source_provenance_roundtrip_and_legacy_compatibility(tmp_path):
    old = save_parse_artifact(tmp_path, ParsedDocument("old", {}, (), ()), engine="builtin")
    assert validate_snapshot(tmp_path, old.name).source_sha256 is None
    new = save_parse_artifact(
        tmp_path, ParsedDocument("new", {}, (), (), "a" * 64), engine="builtin",
    )
    assert validate_snapshot(tmp_path, new.name).source_sha256 == "a" * 64
    manifest = json.loads((new / "manifest.json").read_text(encoding="utf-8"))
    manifest["source_sha256"] = "not-a-hash"
    (new / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="source SHA-256"):
        validate_snapshot(tmp_path, new.name)


def test_non_object_manifest_is_rejected(tmp_path):
    run = save_parse_artifact(tmp_path, ParsedDocument("content", {}, (), ()), engine="builtin")
    (run / "manifest.json").write_text(json.dumps([]), encoding="utf-8")
    with pytest.raises(ValueError, match="manifest"):
        validate_snapshot(tmp_path, run.name)
