# -*- coding: utf-8 -*-
import pymupdf as fitz
PDF = r"D:\Desktop\【正点原子】DNESP32S3开发板\LVGL开发指南-ESP32S3 LVGL移植教程.pdf"
doc = fitz.open(PDF)
for pno in (22,25):
    pg=doc[pno]; print("="*70); print("PAGE",pno+1, "drawings", len(pg.get_drawings()))
    for b in pg.get_text("dict")["blocks"]:
        if b["type"]!=0:
            print(f"  [IMG] {tuple(round(x,1) for x in b['bbox'])}"); continue
        for l in b["lines"]:
            t="".join(s["text"] for s in l["spans"])
            spans=" || ".join(f"{s['font']}/{round(s['size'],1)}:{s['text']!r}" for s in l["spans"])
            print(f"y={l['bbox'][1]:6.1f} x={l['bbox'][0]:6.1f} | {spans[:160]}")
