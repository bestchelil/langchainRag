"""Create a local Markdown preview without altering the raw parse snapshot."""

import argparse
import hashlib
import json
from pathlib import Path


def build_preview(run: Path) -> dict:
    run = run.resolve()
    manifest = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
    raw = (run / "document.md").read_text(encoding="utf-8")
    if hashlib.sha256(raw.encode("utf-8")).hexdigest() != manifest["markdown_sha256"]:
        raise ValueError("raw Markdown checksum mismatch")
    preview = run / "preview"
    preview.mkdir(exist_ok=False)
    content = raw
    extensions = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}
    images_saved = 0
    replacements = 0
    for index, image in enumerate(manifest["images"]):
        local = image["local_file"]
        if local is None:
            continue
        # Only accept filenames produced by our snapshot writer.
        if local != f"image-{index:06d}.bin":
            raise ValueError("unexpected artifact image filename")
        data = (run / local).read_bytes()
        if hashlib.sha256(data).hexdigest() != image["sha256"]:
            raise ValueError("image checksum mismatch")
        extension = extensions.get(image["mime_type"])
        if extension is None:
            continue
        name = f"image-{index:06d}{extension}"
        (preview / name).write_bytes(data)
        images_saved += 1
        reference = image["original_ref"]
        if reference:
            old = f"]({reference})"
            replacements += content.count(old)
            content = content.replace(old, f"]({name})")
    (preview / "preview.md").write_text(content, encoding="utf-8")
    pages = set()
    for span in manifest["sources"]:
        if not 0 <= span["start"] < span["end"] <= len(raw):
            raise ValueError("source span outside raw Markdown")
        locator = json.loads(span["locator_json"])
        if locator.get("type") == "pdf" and isinstance(locator.get("page"), int):
            pages.add(locator["page"])
    report = {
        "markdown_chars": len(raw), "images": len(manifest["images"]),
        "images_saved_for_preview": images_saved, "references_replaced": replacements,
        "source_spans": len(manifest["sources"]), "source_pages": sorted(pages),
        "raw_checksums_verified": True,
        "limitations": ["Preview offsets are not raw source offsets.",
                        "Page coverage does not prove text/table completeness.",
                        "No OCR or model calls were performed."],
    }
    (preview / "validation.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8",
    )
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    args = parser.parse_args()
    print(json.dumps(build_preview(args.run), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
