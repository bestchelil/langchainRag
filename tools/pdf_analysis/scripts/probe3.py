# -*- coding: utf-8 -*-
import pymupdf as fitz, collections
PDF = r"D:\Desktop\【正点原子】DNESP32S3开发板\LVGL开发指南-ESP32S3 LVGL移植教程.pdf"
doc = fitz.open(PDF)
print("== Courier(CourierNewPSMT) char count per page, code line y-range ==")
for pno in range(doc.page_count):
    d = doc[pno].get_text("dict")
    n=0; ys=[]
    for b in d["blocks"]:
        if b["type"]!=0: continue
        for l in b["lines"]:
            if any("Courier" in s["font"] for s in l["spans"]):
                n += sum(len(s["text"]) for s in l["spans"] if "Courier" in s["font"]); ys.append((l["bbox"][1], l["bbox"][3], l["bbox"][0]))
    if n: print(f"p{pno+1:2} chars={n:5} lines={len(ys):3} y={min(y[0] for y in ys):6.1f}..{max(y[1] for y in ys):6.1f} xmin={min(y[2] for y in ys):6.1f}")
print()
print("== drawings page6 (pno5) ==")
for dr in doc[5].get_drawings()[:8]:
    print(dr["type"], "rect", tuple(round(v,1) for v in dr["rect"]), "fill",dr.get("fill"),"color",dr.get("color"),"w",dr.get("width"))
print("... total", len(doc[5].get_drawings()))
