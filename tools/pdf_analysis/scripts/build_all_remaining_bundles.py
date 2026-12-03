"""Build structured bundles for the 5 remaining DNESP32S3 PDFs, sequentially."""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from pdf_analysis.scripts.build_structured_bundle import build_bundle

SRC = Path("D:/Desktop/【正点原子】DNESP32S3开发板")
OUT = Path("pdf_analysis/acceptance/multi")

JOBS = [
    ("DNESP32S3 V1.0 硬件参考手册.pdf", "hardware"),
    ("DNESP32S3开发板使用前必看说明(IDF版)_V1.0.pdf", "readme"),
    ("DNESP32S3使用指南-Arduino版本_V1.1.pdf", "arduino"),
    ("DNESP32S3使用指南-Micropython版_V1.1.pdf", "micropython"),
    ("DNESP32S3使用指南-IDF版_V1.7.pdf", "idf"),
]

for name, slug in JOBS:
    out = OUT / slug
    if out.exists() and any(out.iterdir()):
        print(f"SKIP {slug} (bundle exists)", flush=True)
        continue
    t0 = time.time()
    print(f"START {slug} <- {name}", flush=True)
    try:
        report = build_bundle(SRC / name, out)
    except Exception as exc:
        print(f"FAIL {slug}: {type(exc).__name__}: {exc}", flush=True)
        raise
    summary = {k: v for k, v in report.items() if k != "per_page"}
    print(f"DONE {slug} in {time.time()-t0:.1f}s: {json.dumps(summary, ensure_ascii=False)}", flush=True)

print("ALL BUNDLES BUILT", flush=True)
