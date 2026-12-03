"""Export a validated PDF bundle into browsable folders without changing the bundle."""

import argparse
import csv
import json
from io import StringIO
from pathlib import Path

from backend.app.services.structured_bundle import load_structured_bundle


def export(bundle: Path, output: Path) -> dict:
    load_structured_bundle(bundle)  # Reject unresolved seams and stale sources.

    def read_json(name: str):
        return json.loads((bundle / name).read_text(encoding="utf-8"))

    def write_file(relative: str, data: bytes) -> None:
        path = output / relative
        if not path.resolve().is_relative_to(output.resolve()):
            raise ValueError(f"Output path escapes the export: {relative}")
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            with path.open("xb") as stream:
                stream.write(data)
        if path.read_bytes() != data:
            raise ValueError(f"Existing or written file differs: {path}")

    def write_text(relative: str, value: str) -> None:
        write_file(relative, value.encode("utf-8"))

    def write_json(relative: str, value) -> None:
        write_text(relative, json.dumps(value, ensure_ascii=False, indent=2) + "\n")

    manifest = read_json("elements.json")
    elements = [{**item, "element_index": index}
                for index, item in enumerate(manifest["elements"])]
    sections = [item for item in elements if item["type"] == "heading"]
    write_file("structure/structure.md", (bundle / "structure.md").read_bytes())
    write_json("structure/chapters.json", {"toc": manifest["toc"], "headings": sections})

    text = [item for item in elements if item["type"] in {"paragraph", "banner", "caption"}]
    write_json("text/text.json", text)
    write_text("text/text.md", "# 正文、封面文字及图表题\n\n" + "\n\n".join(
        f'### 第 {item["page"]} 页 · {item["element_index"]}\n\n{item["text"]}' for item in text
    ) + "\n")

    codes = [item for item in elements if item["type"] == "code"]
    for number, item in enumerate(codes, start=1):
        pages = item["pages"]
        item["file"] = f'code/{number:02d}_p{pages[0]:02d}-p{pages[-1]:02d}.c'
        write_text(item["file"], item["text"])
    write_json("code/index.json", [{k: v for k, v in item.items() if k != "text"} for item in codes])
    write_file("code/code_continuity.json", (bundle / "code_continuity.json").read_bytes())
    write_file("code/code_continuity.md", (bundle / "code_continuity.md").read_bytes())

    images = [item for item in read_json("images.json") if not item.get("repeating_decor")]
    placements = [item for item in elements if item["type"] == "image"]
    if {item["file"] for item in images} != {item["file"] for item in placements}:
        raise ValueError("Image manifest and document placements disagree")
    for item in images:
        write_file(item["file"], (bundle / item["file"]).read_bytes())
    write_json("images/index.json", {"assets": images, "placements": placements})

    tables_payload = read_json("tables.normalized.json")
    tables = tables_payload["tables"]
    write_json("tables/tables.normalized.json", tables_payload)
    for table in tables:
        stream = StringIO(newline="")
        writer = csv.writer(stream)
        for row in table["rows"]:
            writer.writerow([cell for value, span in zip(row["cells"], row["col_spans"], strict=True)
                             for cell in [value, *([""] * (span - 1))]])
        # BOM for Excel; JSON retains spans and geometry, CSV is just a flat reading view.
        write_file(f'tables/{table["id"]}.csv', stream.getvalue().encode("utf-8-sig"))

    overview = (bundle / "document.md").read_text(encoding="utf-8")
    write_text("document.md", overview.replace("见 tables.json", "见 tables/tables.normalized.json"))
    counts = {"headings": len(sections), "paragraphs": sum(x["type"] == "paragraph" for x in text),
              "text_items": len(text), "code_blocks": len(codes),
              "cross_page_code": sum(len(x["pages"]) > 1 for x in codes),
              "images": len(images), "tables": len(tables),
              "cross_page_tables": sum(len(x["pages"]) > 1 for x in tables)}
    write_json("manifest.json", {"pdf": manifest["pdf"], "pdf_sha256": manifest.get("pdf_sha256"),
                                 "page_count": manifest["page_count"], "counts": counts})
    write_text("README.md", "# PDF 分类导出\n\n"
               "- [文档总览](document.md) · [来源及统计](manifest.json)\n"
               "- [章节结构](structure/structure.md) · [章节坐标](structure/chapters.json)\n"
               "- [正文及题注](text/text.md) · [文字坐标](text/text.json)\n"
               "- [代码索引](code/index.json)（同目录 `.c` 是摘录，不保证可独立编译）"
               " · [跨页验证](code/code_continuity.md)\n"
               "- [图片索引](images/index.json)（不含重复页眉标识）\n"
               "- [表格及跨页来源](tables/tables.normalized.json)"
               " · [跨页表 T06](tables/T06.csv)（CSV 是平面视图，合并单元格与页码以 JSON 为准）\n\n"
               "索引中的资源路径相对于本目录。此目录是浏览与复用用的分类导出，"
               "不替代原结构化入库包。\n")
    return counts


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--bundle", required=True, type=Path)
    cli.add_argument("--output", required=True, type=Path)
    args = cli.parse_args()
    print(json.dumps(export(args.bundle, args.output), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
