# -*- coding: utf-8 -*-
import pymupdf as fitz
PDF = r"D:\Desktop\【正点原子】DNESP32S3开发板\LVGL开发指南-ESP32S3 LVGL移植教程.pdf"
doc = fitz.open(PDF)
for pno in (6,22,25,30):
    pg=doc[pno]; print("="*60); print("PAGE",pno+1)
    for b in pg.get_text("dict")["blocks"]:
        if b["type"]!=0: continue
        for l in b["lines"]:
            t="".join(s["text"] for s in l["spans"])
            fonts=sorted({s["font"].split("-")[0] for s in l["spans"]})
            tag="PURE-COURIER" if fonts==["CourierNewPSMT"] else ("MIXED" if "CourierNewPSMT" in fonts else "")
            if "Courier" in "".join(fonts) or tag:
                print(f"y={l['bbox'][1]:6.1f} x={l['bbox'][0]:6.1f}..{l['bbox'][2]:6.1f} {tag:14} |{t}|")
