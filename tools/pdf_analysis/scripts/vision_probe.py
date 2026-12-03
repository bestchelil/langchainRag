# -*- coding: utf-8 -*-
"""探针：摸清页面正文区/页眉页脚位置与字体分布，给 vision_strip.py 定裁剪边界。"""
import sys
from pathlib import Path

import pymupdf

PDF = Path(r"D:\Desktop\【正点原子】DNESP32S3开发板\LVGL开发指南-ESP32S3 LVGL移植教程.pdf")

doc = pymupdf.open(PDF)
print("pages:", doc.page_count)
for pno in (1, 2, 7, 8, 23, 24, 31):
    page = doc[pno - 1]
    r = page.rect
    blocks = page.get_text("dict")["blocks"]
    lines = []
    for b in blocks:
        if b.get("type") != 0:
            continue
        for ln in b["lines"]:
            txt = "".join(s["text"] for s in ln["spans"])
            if not txt.strip():
                continue
            sizes = sorted({round(s["size"], 2) for s in ln["spans"]})
            fonts = sorted({s["font"] for s in ln["spans"]})
            lines.append((ln["bbox"], txt, sizes, fonts))
    lines.sort(key=lambda t: (t[0][1], t[0][0]))
    print(f"\n===== page {pno}  rect={r.width:.1f}x{r.height:.1f}")
    for bbox, txt, sizes, fonts in lines[:6]:
        print(f"  TOP  y0={bbox[1]:6.1f} y1={bbox[3]:6.1f} size={sizes} font={fonts} | {txt[:60]}")
    print("   ...")
    for bbox, txt, sizes, fonts in lines[-6:]:
        print(f"  BOT  y0={bbox[1]:6.1f} y1={bbox[3]:6.1f} size={sizes} font={fonts} | {txt[:60]}")
    drawings = page.get_drawings()
    print(f"  text lines={len(lines)} drawings={len(drawings)}")
    if drawings:
        xs0 = min(d["rect"].x0 for d in drawings)
        xs1 = max(d["rect"].x1 for d in drawings)
        ys0 = min(d["rect"].y0 for d in drawings)
        ys1 = max(d["rect"].y1 for d in drawings)
        print(f"  drawings bbox: x {xs0:.1f}..{xs1:.1f}  y {ys0:.1f}..{ys1:.1f}")
doc.close()
