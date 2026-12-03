# -*- coding: utf-8 -*-
"""定位「代码块底纹」（灰色填充矩形）跨页情况，产出值得做画面校验的相邻页对。"""
import pymupdf

PDF = r"D:\Desktop\【正点原子】DNESP32S3开发板\LVGL开发指南-ESP32S3 LVGL移植教程.pdf"
FOOTER_TOP = 776.0

doc = pymupdf.open(PDF)
info = {}
for pno in range(1, doc.page_count + 1):
    page = doc[pno - 1]
    rects = []
    for d in page.get_drawings():
        r = d["rect"]
        if d.get("fill") is None:
            continue
        # 代码底纹：宽 > 300pt，高 > 8pt
        if r.width > 300 and r.height > 8:
            rects.append((round(r.x0, 1), round(r.y0, 1), round(r.x1, 1), round(r.y1, 1), d.get("fill")))
    # 代码字行（CourierNew）
    code_lines = []
    for b in page.get_text("dict")["blocks"]:
        if b.get("type") != 0:
            continue
        for ln in b["lines"]:
            fonts = {s["font"] for s in ln["spans"]}
            txt = "".join(s["text"] for s in ln["spans"])
            if txt.strip() and any("Courier" in f for f in fonts):
                code_lines.append((round(ln["bbox"][1], 1), round(ln["bbox"][3], 1), txt))
    code_lines.sort()
    info[pno] = {"shading": rects, "code": code_lines}

for pno in range(1, doc.page_count + 1):
    d = info[pno]
    sh = d["shading"]
    cl = d["code"]
    if not sh and not cl:
        continue
    last = cl[-1] if cl else None
    first = cl[0] if cl else None
    print(f"p{pno:02d}: shading={len(sh)} codeLines={len(cl)} "
          f"bodyTop={'%.1f' % first[0] if first else '-'} bodyBot={'%.1f' % last[1] if last else '-'}")
    for s in sh:
        print(f"      shade x{s[0]}..{s[2]}  y{s[1]}..{s[3]}  fill={s[4]}")
    if cl:
        print(f"      first: {cl[0][2][:56]}")
        print(f"      last : {cl[-1][2][:56]}")

print("\n===== 相邻页对：上一页代码贴底 & 下一页顶部即代码 =====")
for pno in range(1, doc.page_count):
    a, b = info[pno], info[pno + 1]
    if not a["code"] or not b["code"]:
        continue
    a_bot = a["code"][-1][1]
    b_top = b["code"][0][0]
    if a_bot > 700 and b_top < 100:
        print(f"  p{pno:02d}->p{pno+1:02d}  A末行y1={a_bot:.1f}  B首行y0={b_top:.1f}  "
              f"| A:{a['code'][-1][2].strip()[:34]}  ->  B:{b['code'][0][2].strip()[:34]}")
doc.close()
