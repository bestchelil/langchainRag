# -*- coding: utf-8 -*-
import pymupdf as fitz
PDF = r"D:\Desktop\【正点原子】DNESP32S3开发板\LVGL开发指南-ESP32S3 LVGL移植教程.pdf"
doc = fitz.open(PDF)
for pno in (4,5):
    pg = doc[pno]
    print("="*70); print("PAGE", pno+1, "rect", pg.rect)
    d = pg.get_text("dict")
    for b in d["blocks"]:
        if b["type"]!=0:
            print(f"[IMG block] bbox={tuple(round(x,1) for x in b['bbox'])} w={b.get('width')} h={b.get('height')}")
            continue
        for l in b["lines"]:
            txt = "".join(s["text"] for s in l["spans"])
            f = "/".join(sorted({s["font"] for s in l["spans"]}))
            sz = round(l["spans"][0]["size"],1)
            print(f"y={l['bbox'][1]:6.1f} x={l['bbox'][0]:6.1f} sz={sz:4} {f:28} |{txt}|")
