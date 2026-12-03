# -*- coding: utf-8 -*-
import pymupdf as fitz, json
PDF = r"D:\Desktop\【正点原子】DNESP32S3开发板\LVGL开发指南-ESP32S3 LVGL移植教程.pdf"
doc = fitz.open(PDF)
out=[]
for pno in range(doc.page_count):
    pg=doc[pno]
    tabs = pg.find_tables(strategy="lines")
    if tabs.tables:
        for t in tabs.tables:
            b=tuple(round(v,1) for v in t.bbox)
            out.append(dict(page=pno+1, bbox=b, nrow=len(t.rows), ncol=t.col_count, ext=t.extract()[:2]))
for o in out:
    print(o["page"], o["bbox"], f"rows={o['nrow']} cols={o['ncol']}", [str(r)[:70] for r in o["ext"]])
print("total tables(lines)", len(out))
