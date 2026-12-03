"""Offline LVGL chunk coverage comparison. Does not call Embedding, SQL or Milvus."""

import argparse
import json
import re
from pathlib import Path

from backend.app.services.structured_ingest import plan_structured_pdf

# Grounded lexical probes, not estimates of online Recall@k or answer quality.
PROBES = (
    ("源码下载链接", "prose", 5, "github.com"),
    ("源码文件图", "figure", 5, "图1.1.2"),
    ("examples 文件说明", "table", 6, "examples"),
    ("移植实例目录", "table", 6, "porting"),
    ("RGB 屏初始化代码", "code", 7, "lv_port_disp_init"),
    ("注册显示驱动代码", "code", 9, "lv_disp_drv_register"),
    ("触控读取代码", "code", 11, "touchpad_read"),
    ("跨页 include 示例", "code", 13, "#include"),
    ("旋转标志代码", "code", 25, "sw_rotate"),
    ("旋转示意图", "figure", 25, "图2.3.3.1"),
    ("API 表第 25 页证据", "table", 25, "lv_disp_get_offset_x"),
    ("API 表第 26 页证据", "table", 26, "lv_disp_get_offset_y"),
    ("音乐 Demo 字体图", "figure", 14, "图1.5.1"),
    ("时基参数代码", "code", 29, "lv_tick_elaps"),
)


def _normalized(text: str) -> str:
    return re.sub(r"\s+", "", text).casefold()


def report(pdf: Path, bundle: Path, version: str) -> dict:
    _, _, parents, _ = plan_structured_pdf(pdf, bundle, rule_version=version)
    children = [child for parent in parents for child in parent.children]
    probes = []
    for name, kind, page, needle in PROBES:
        matches = [
            child.seq for child in children
            if (child.block_type or "") in {
                "prose": {"prose", "text", "listitem"},
                "figure": {"figure", "image", "caption"},
            }.get(kind, {kind})
            and page in child.source_metadata.get("pages", [])
            and _normalized(needle) in _normalized(child.content)
        ]
        probes.append({"probe": name, "page": page, "matching_child_seqs": matches})
    return {"version": version, "parents": len(parents), "children": len(children),
            "covered": sum(bool(probe["matching_child_seqs"]) for probe in probes),
            "probes": probes}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pdf", type=Path, required=True)
    parser.add_argument("--bundle", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps({
        "metric": "offline_exact_lexical_coverage_by_kind_and_page",
        "results": [report(args.pdf, args.bundle, version)
                    for version in ("structured-v1", "structured-v2")],
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
