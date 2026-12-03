"""Isolation checks for future administrator-only knowledge source imports.

No files, vectors or database rows are created by this module. Legacy retrieval
must not be used for sources admitted to the isolated knowledge-base path.
"""

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ValidatedSnapshot:
    markdown: str
    markdown_sha256: str
    engine: str
    source_sha256: str | None = None
    snapshot_id: str | None = None


def validate_snapshot(
    root: Path, run_id: str, *, max_bytes: int = 10 * 1024 * 1024,
) -> ValidatedSnapshot:
    """Validate a completed snapshot under a server-controlled root.

    Only a single hex run ID is accepted, not a client-supplied path. Existing
    manifest hashes cover normalized text for compatibility with Windows output;
    source file identity must be verified independently before DB association.
    """
    if len(run_id) != 32 or any(c not in "0123456789abcdef" for c in run_id):
        raise ValueError("invalid snapshot identifier")
    if max_bytes <= 0:
        raise ValueError("invalid size limit")
    root = root.resolve(strict=True)
    run = root / run_id
    if run.is_symlink() or not run.is_dir():
        raise ValueError("invalid snapshot directory")
    manifest_path, markdown_path = run / "manifest.json", run / "document.md"
    if manifest_path.is_symlink() or markdown_path.is_symlink():
        raise ValueError("snapshot symlinks are not allowed")
    for path in (manifest_path, markdown_path):
        if not path.is_file() or path.stat().st_size > max_bytes:
            raise ValueError("snapshot file missing or too large")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise ValueError("invalid snapshot manifest")
    markdown = markdown_path.read_text(encoding="utf-8")
    digest = hashlib.sha256(markdown.encode("utf-8")).hexdigest()
    if (manifest.get("schema_version") != 1 or manifest.get("markdown_sha256") != digest
            or manifest.get("offset_unit") != "unicode_code_point"):
        raise ValueError("invalid snapshot manifest or checksum")
    engine = manifest.get("engine")
    if not isinstance(engine, str) or not engine:
        raise ValueError("invalid snapshot engine")
    source_digest = manifest.get("source_sha256")
    if source_digest is not None and (
        not isinstance(source_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", source_digest)
    ):
        raise ValueError("invalid snapshot source SHA-256")
    return ValidatedSnapshot(markdown, digest, engine, source_digest, run_id)
