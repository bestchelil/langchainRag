"""Ingest the 5 remaining DNESP32S3 PDFs into the live configured stores, sequentially."""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.app.services.structured_ingest import ingest_structured_pdf
from backend.db.session import get_session_factory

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
    pdf = SRC / name
    bundle = OUT / slug
    t0 = time.time()
    print(f"INGEST START {slug}", flush=True)
    try:
        with get_session_factory()() as session:
            doc = ingest_structured_pdf(session, pdf, bundle)
        print(f"INGEST DONE {slug} in {time.time()-t0:.1f}s: "
              f"id={doc.id} status={doc.status} children={doc.chunk_count} "
              f"version={doc.index_version}", flush=True)
    except Exception as exc:
        print(f"INGEST FAIL {slug}: {type(exc).__name__}: {exc}", flush=True)
        raise

print("ALL INGESTS DONE", flush=True)
