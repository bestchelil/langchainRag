"""Immutable raw parse snapshots, deliberately separate from live document indexes."""

import hashlib
import json
from dataclasses import asdict
from pathlib import Path
from uuid import uuid4

from backend.app.services.parse_sources import image_reference_map
from backend.app.services.weknora_reader import ParsedDocument


def save_parse_artifact(root: Path, parsed: ParsedDocument, *, engine: str) -> Path:
    """Save to a fresh run directory; manifest is the completion marker.

    Original filenames/references are metadata only, never filesystem paths.
    Remote storage references are recorded, never automatically downloaded.
    Failed writes may leave an incomplete directory, but no completion manifest.
    """
    references = image_reference_map(parsed)
    root = root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    run = root / uuid4().hex
    run.mkdir()
    (run / "document.md").write_text(parsed.markdown, encoding="utf-8")
    images = []
    for index, image in enumerate(parsed.images):
        local_name = None
        digest = None
        if image.data:
            local_name = f"image-{index:06d}.bin"
            with (run / local_name).open("xb") as target:
                target.write(image.data)
            digest = hashlib.sha256(image.data).hexdigest()
        images.append({
            "filename": image.filename,
            "original_ref": image.original_ref,
            "mime_type": image.mime_type,
            "storage_key": image.storage_key,
            "local_file": local_name,
            "sha256": digest,
        })
    manifest = {
        "schema_version": 1,
        "engine": engine,
        "source_sha256": parsed.source_sha256,
        "markdown_sha256": hashlib.sha256(parsed.markdown.encode("utf-8")).hexdigest(),
        "metadata": parsed.metadata,
        "sources": [asdict(source) for source in parsed.sources],
        "images": images,
        "image_reference_indices": references,
        "offset_unit": "unicode_code_point",
    }
    # Serialize before opening the manifest so serialization errors cannot leave
    # a misleading completion marker. Consumers require valid JSON + checksums.
    payload = json.dumps(manifest, ensure_ascii=False, indent=2)
    pending = run / "manifest.pending"
    with pending.open("x", encoding="utf-8") as target:
        target.write(payload)
    pending.rename(run / "manifest.json")
    return run
