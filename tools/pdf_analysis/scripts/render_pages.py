# -*- coding: utf-8 -*-
"""把目标 PDF 逐页渲染成 PNG，供画面级（像素）校验使用。

用法（在本工作区根目录）：
    .venv\\Scripts\\python.exe pdf_analysis\\scripts\\render_pages.py --dpi 150

输出：pdf_analysis/out/vision/pages/page_01.png ... page_NN.png
"""
import argparse
import sys
from pathlib import Path

import pymupdf

DEFAULT_PDF = Path(
    r"D:\Desktop\【正点原子】DNESP32S3开发板\LVGL开发指南-ESP32S3 LVGL移植教程.pdf"
)
DEFAULT_OUT = Path(r"D:\Desktop\DemoProject\langchainRag\pdf_analysis\out\vision\pages")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pdf", default=str(DEFAULT_PDF))
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--dpi", type=int, default=150)
    ap.add_argument("--pages", default="", help="可选：如 7,8 或 1-5，默认全部")
    args = ap.parse_args()

    pdf_path = Path(args.pdf)
    if not pdf_path.exists():
        print(f"[FATAL] PDF not found: {pdf_path}")
        return 2

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    zoom = args.dpi / 72.0
    mat = pymupdf.Matrix(zoom, zoom)

    doc = pymupdf.open(pdf_path)
    total = doc.page_count
    want = set()
    if args.pages:
        for part in args.pages.split(","):
            part = part.strip()
            if "-" in part:
                a, b = part.split("-", 1)
                want.update(range(int(a), int(b) + 1))
            elif part:
                want.add(int(part))
    pages = [p for p in range(1, total + 1) if not want or p in want]

    print(f"PDF: {pdf_path.name}")
    print(f"pages: {total}, rendering {len(pages)} at {args.dpi} dpi -> {out_dir}")
    for pno in pages:
        page = doc[pno - 1]
        pix = page.get_pixmap(matrix=mat, alpha=False)
        dst = out_dir / f"page_{pno:02d}.png"
        pix.save(dst)
        print(f"  page {pno:02d}: {pix.width}x{pix.height} -> {dst.name}")
    doc.close()
    print("done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
