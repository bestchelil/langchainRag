"""Compare explicit raw parse snapshots without modifying either artifact."""

import argparse
import hashlib
import json
from dataclasses import asdict
from pathlib import Path

from backend.app.services.table_alignment import align_table_rows
from backend.app.services.table_continuation_review import find_continuation_candidates
from backend.app.services.weknora_reader import SourceSpan


def load_snapshot(path: Path) -> tuple[dict, str]:
    """Reject altered snapshots before comparing their content or offsets."""
    manifest = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
    raw = (path / "document.md").read_text(encoding="utf-8")
    if hashlib.sha256(raw.encode("utf-8")).hexdigest() != manifest.get("markdown_sha256"):
        raise ValueError("snapshot Markdown checksum mismatch")
    return manifest, raw


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("enhanced", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    manifest, raw = load_snapshot(args.baseline)
    _, enhanced = load_snapshot(args.enhanced)
    spans = tuple(SourceSpan(**item) for item in manifest["sources"])
    results = align_table_rows(enhanced, raw, spans)
    payload = {
        "status": "candidates_only_not_verified_alignment",
        "rows": [asdict(item) for item in results],
        "continuations": [asdict(item) for item in find_continuation_candidates(enhanced)],
        "counts": {status: sum(item.status == status for item in results)
                   for status in ("candidate", "ambiguous", "unresolved")},
    }
    with args.output.open("x", encoding="utf-8") as target:
        json.dump(payload, target, ensure_ascii=False, indent=2)
    print(json.dumps(payload["counts"]))


if __name__ == "__main__":
    main()
