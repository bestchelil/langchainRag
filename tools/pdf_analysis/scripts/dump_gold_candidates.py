"""Dump candidate gold needles per document for manual question authoring."""
import json
import re
import sys
import unicodedata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

DOCS = [
    ("DNESP32S3 V1.0 硬件参考手册.pdf", "hardware"),
    ("DNESP32S3开发板使用前必看说明(IDF版)_V1.0.pdf", "readme"),
    ("DNESP32S3使用指南-Arduino版本_V1.1.pdf", "arduino"),
    ("DNESP32S3使用指南-Micropython版_V1.1.pdf", "micropython"),
    ("DNESP32S3使用指南-IDF版_V1.7.pdf", "idf"),
]
BASE = Path("pdf_analysis/acceptance/multi")


def norm(s, table=False):
    if table:
        s = s.replace(" | ", " ")
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s)).casefold()


def show(text):
    return text.replace("\n", " ")[:180]


for filename, slug in DOCS:
    el = json.loads((BASE / slug / "elements.json").read_text(encoding="utf-8"))
    tab = json.loads((BASE / slug / "tables.normalized.json").read_text(encoding="utf-8"))
    elements = el["elements"]
    print(f"\n========== {filename} ({slug}) ==========")
    paras = [e for e in elements if e["type"] == "paragraph" and len(e.get("text", "")) >= 45]
    codes = [e for e in elements if e["type"] == "code" and e.get("text")]
    caps = [e for e in elements if e["type"] == "caption" and e.get("text")]
    print(f"-- paragraphs({len(paras)}) codes({len(codes)}) captions({len(caps)}) tables({len(tab['tables'])})")
    # sample distinctive paragraphs spread across pages
    seen_pages = set()
    for e in paras:
        if e["page"] in seen_pages:
            continue
        seen_pages.add(e["page"])
        print(f"[prose] p{e['page']}: {show(e['text'])}")
        if len(seen_pages) >= 6:
            break
    # a few code samples
    for e in codes[:: max(1, len(codes) // 5)][:5]:
        first = e["text"].split("\n")[0]
        print(f"[code] p{e['page']}: {show(e['text'])}")
    # a few captions
    for e in caps[:: max(1, len(caps) // 5)][:5]:
        print(f"[caption] p{e['page']}: {show(e['text'])}")
    # tables: header + one data row each for first few tables
    for t in tab["tables"][:6]:
        hdr = " | ".join(t.get("header", []))
        data = t.get("rows", [])
        row = next((r for r in data if r.get("role") == "data"), data[-1] if data else None)
        rcells = " | ".join(row["cells"]) if row else ""
        pg = t["pages"][0] if t.get("pages") else "?"
        print(f"[table] p{pg} id={t.get('id')}: HEADER={show(hdr)}  ROW={show(rcells)}")
