"""Dump substantive prose paragraphs from the middle of each doc for question authoring."""
import json
import re
import sys
import unicodedata
from pathlib import Path

DOCS = [
    ("DNESP32S3 V1.0 硬件参考手册.pdf", "hardware", 24),
    ("DNESP32S3开发板使用前必看说明(IDF版)_V1.0.pdf", "readme", 5),
    ("DNESP32S3使用指南-Arduino版本_V1.1.pdf", "arduino", 278),
    ("DNESP32S3使用指南-Micropython版_V1.1.pdf", "micropython", 294),
    ("DNESP32S3使用指南-IDF版_V1.7.pdf", "idf", 640),
]
BASE = Path("pdf_analysis/acceptance/multi")


def show(t):
    return t.replace("\n", " ")[:200]


for filename, slug, pages in DOCS:
    el = json.loads((BASE / slug / "elements.json").read_text(encoding="utf-8"))
    paras = [e for e in el["elements"]
             if e["type"] == "paragraph" and len(e.get("text", "")) >= 50]
    lo, hi = int(pages * 0.35), int(pages * 0.75)
    mid = [e for e in paras if lo <= e["page"] <= hi and len(e.get("text", "")) >= 30]
    print(f"\n===== {slug} (pages {lo}-{hi}, {len(mid)} mid paras) =====")
    for e in mid[:: max(1, len(mid) // 12)][:12]:
        print(f"[prose] p{e['page']}: {show(e['text'])}")
