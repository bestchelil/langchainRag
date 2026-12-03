# -*- coding: utf-8 -*-
import sys, collections, json
import pymupdf as fitz
PDF = r"D:\Desktop\【正点原子】DNESP32S3开发板\LVGL开发指南-ESP32S3 LVGL移植教程.pdf"
doc = fitz.open(PDF)
print("pages", doc.page_count)
pg = doc[0]
print("size", pg.rect)
fonts = collections.Counter()
sizes = collections.Counter()
for pno in range(doc.page_count):
    d = doc[pno].get_text("dict")
    for b in d["blocks"]:
        if b["type"] != 0: continue
        for l in b["lines"]:
            for s in l["spans"]:
                fonts[(s["font"], round(s["size"],1), s.get("flags"))] += len(s["text"])
                sizes[round(s["size"],1)] += len(s["text"])
print("--- fonts (font,size,flags) -> chars ---")
for k,v in fonts.most_common(25): print(k, v)
print("--- sizes ---")
for k,v in sizes.most_common(15): print(k, v)
# images per page
tot=0
per=[]
for pno in range(doc.page_count):
    imgs = doc[pno].get_images(full=True)
    per.append((pno+1, len(imgs)))
    tot += len(imgs)
print("images total", tot, per)
# drawings
for pno in [0,4,5,6]:
    dr = doc[pno].get_drawings()
    print("page",pno+1,"drawings",len(dr), collections.Counter((x["type"], x.get("fill") is not None) for x in dr))
