# -*- coding: utf-8 -*-
"""vision_strip.py —— 生成「跨页拼接条」图，用于肉眼判断代码块/表格是否被页边界切断。

给定 (页码A, 页码B)，输出一张图：
    [A 页下半部分：y 从 60% 到页脚之上]
    [红色分界带：标注 A | B 分界]
    [B 页上半部分：y 从正文顶部到 40%]
纵向堆叠（默认，符合阅读流向）或横向并排（--layout hstack，便于比对表格列宽）。

用法：
    # 单对
    .venv\\Scripts\\python.exe pdf_analysis\\scripts\\vision_strip.py 7 8
    # 多对（位置参数成对出现）
    .venv\\Scripts\\python.exe pdf_analysis\\scripts\\vision_strip.py 7 8 23 24 25 26
    # 或用 --pair
    .venv\\Scripts\\python.exe pdf_analysis\\scripts\\vision_strip.py --pair 7-8 --pair 23-24
    # 横向并排
    .venv\\Scripts\\python.exe pdf_analysis\\scripts\\vision_strip.py 7 8 --layout hstack

输出默认：pdf_analysis/out/vision/strips/strip_p07_p08.png
"""
import argparse
import sys
from pathlib import Path

import pymupdf

DEFAULT_PDF = Path(
    r"D:\Desktop\【正点原子】DNESP32S3开发板\LVGL开发指南-ESP32S3 LVGL移植教程.pdf"
)
DEFAULT_OUT = Path(r"D:\Desktop\DemoProject\langchainRag\pdf_analysis\out\vision\strips")

# 版面常量（单位 pt；A4 = 595.3 x 841.9）
BODY_TOP = 76.0      # 页眉横线（y≈74）之下正文起始
FOOTER_TOP = 776.0   # 页码（y≈782.5..792.5）之上

CJK_FONT = "china-ss"
FALLBACK_FONT = "helv"


def _text(page, x, y, s, size=9, color=(0, 0, 0)):
    """插入文本，优先中文字体，失败则退化为 ASCII。"""
    try:
        page.insert_text((x, y), s, fontname=CJK_FONT, fontsize=size, color=color)
    except Exception:
        safe = s.encode("ascii", "replace").decode("ascii")
        page.insert_text((x, y), safe, fontname=FALLBACK_FONT, fontsize=size, color=color)


def body_span(page):
    """返回 (正文顶, 正文底)——排除页眉页脚后的实际内容带。"""
    h = page.rect.height
    top = BODY_TOP
    bottom = FOOTER_TOP
    lo, hi = None, None
    for b in page.get_text("blocks"):
        x0, y0, x1, y1 = b[:4]
        if y1 < 74.5:          # 页眉
            continue
        if y0 >= FOOTER_TOP:   # 页码
            continue
        lo = y0 if lo is None else min(lo, y0)
        hi = y1 if hi is None else max(hi, y1)
    if lo is not None:
        top = max(top, min(lo, h * 0.6))
    if hi is not None:
        bottom = min(bottom, max(hi, h * 0.4))
    return top, bottom


def crop_rect(page, kind, a_top_frac=0.60, b_bot_frac=0.40):
    """kind='bottom' → A 页下半；kind='top' → B 页上半。"""
    h = page.rect.height
    w = page.rect.width
    top, bottom = body_span(page)
    if kind == "bottom":
        y0 = max(h * a_top_frac, top)
        y1 = min(FOOTER_TOP, bottom + 6)
    else:
        y0 = max(0.0, min(top - 4, h * 0.5))
        y1 = min(h * b_bot_frac, bottom + 6)
    if y1 <= y0:
        y1 = min(h * 0.95, y0 + 120)
    return pymupdf.Rect(0, y0, w, y1)


def build_strip(doc, pa, pb, dpi, layout, out_dir, a_top_frac, b_bot_frac):
    page_a = doc[pa - 1]
    page_b = doc[pb - 1]
    mat = pymupdf.Matrix(dpi / 72.0, dpi / 72.0)

    ra = crop_rect(page_a, "bottom", a_top_frac, b_bot_frac)
    rb = crop_rect(page_b, "top", a_top_frac, b_bot_frac)
    pix_a = page_a.get_pixmap(matrix=mat, clip=ra, alpha=False)
    pix_b = page_b.get_pixmap(matrix=mat, clip=rb, alpha=False)

    W = page_a.rect.width
    MARGIN = 8.0
    BAR = 15.0       # 顶部说明条
    SEP = 24.0       # 分界带
    GAP = 6.0

    label_a = f"P{pa:02d} bottom  y {ra.y0:.0f}..{ra.y1:.0f}pt  ({pix_a.width}x{pix_a.height}px @{dpi}dpi)"
    label_b = f"P{pb:02d} top     y {rb.y0:.0f}..{rb.y1:.0f}pt  ({pix_b.width}x{pix_b.height}px @{dpi}dpi)"
    sep_txt = f"▼ P{pa:02d} 页底  ┃  页边界  ┃  P{pb:02d} 页顶 ▼   ——请判断上下两段代码/表格是否连续"

    if layout == "vstack":
        page_w = W + MARGIN * 2
        page_h = MARGIN + BAR + ra.height + GAP + SEP + GAP + BAR + rb.height + MARGIN
    else:
        page_w = MARGIN * 3 + W * 2
        page_h = MARGIN + BAR + max(ra.height, rb.height) + MARGIN

    out = pymupdf.open()
    np = out.new_page(width=page_w, height=page_h)

    if layout == "vstack":
        y = MARGIN
        _text(np, MARGIN, y + 11, label_a, 9, (0.25, 0.0, 0.55))
        y += BAR
        np.insert_image(pymupdf.Rect(MARGIN, y, MARGIN + ra.width, y + ra.height), pixmap=pix_a)
        np.draw_rect(pymupdf.Rect(MARGIN, y, MARGIN + ra.width, y + ra.height),
                     color=(0.55, 0.55, 0.55), width=0.5)
        y += ra.height + GAP
        # 分界带
        np.draw_rect(pymupdf.Rect(0, y, page_w, y + SEP), color=None, fill=(0.86, 0.10, 0.10))
        _text(np, MARGIN, y + SEP * 0.68, sep_txt, 9, (1, 1, 1))
        y += SEP + GAP
        _text(np, MARGIN, y + 11, label_b, 9, (0.25, 0.0, 0.55))
        y += BAR
        np.insert_image(pymupdf.Rect(MARGIN, y, MARGIN + rb.width, y + rb.height), pixmap=pix_b)
        np.draw_rect(pymupdf.Rect(MARGIN, y, MARGIN + rb.width, y + rb.height),
                     color=(0.55, 0.55, 0.55), width=0.5)
    else:
        y = MARGIN
        _text(np, MARGIN, y + 11, label_a + "   ｜  " + label_b, 9, (0.25, 0.0, 0.55))
        y += BAR
        x = MARGIN
        np.insert_image(pymupdf.Rect(x, y, x + ra.width, y + ra.height), pixmap=pix_a)
        np.draw_rect(pymupdf.Rect(x, y, x + ra.width, y + ra.height),
                     color=(0.55, 0.55, 0.55), width=0.5)
        x += W + MARGIN
        np.draw_rect(pymupdf.Rect(x - MARGIN * 0.5 - 1, 0, x - MARGIN * 0.5 + 1, page_h),
                     color=None, fill=(0.86, 0.10, 0.10))
        np.insert_image(pymupdf.Rect(x, y, x + rb.width, y + rb.height), pixmap=pix_b)
        np.draw_rect(pymupdf.Rect(x, y, x + rb.width, y + rb.height),
                     color=(0.55, 0.55, 0.55), width=0.5)

    out_dir.mkdir(parents=True, exist_ok=True)
    dst = out_dir / f"strip_p{pa:02d}_p{pb:02d}.png"
    np.get_pixmap(matrix=pymupdf.Matrix(dpi / 72.0, dpi / 72.0), alpha=False).save(dst)
    out.close()
    return dst, ra, rb, pix_a, pix_b


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("pages", nargs="*", type=int, help="成对出现：A B [A B ...]")
    ap.add_argument("--pair", action="append", default=[], help="如 7-8，可重复")
    ap.add_argument("--pdf", default=str(DEFAULT_PDF))
    ap.add_argument("--out-dir", default=str(DEFAULT_OUT))
    ap.add_argument("--dpi", type=int, default=150)
    ap.add_argument("--layout", choices=["vstack", "hstack"], default="vstack")
    ap.add_argument("--a-top-frac", type=float, default=0.60)
    ap.add_argument("--b-bot-frac", type=float, default=0.40)
    args = ap.parse_args()

    pairs = []
    for spec in args.pair:
        a, b = spec.split("-", 1)
        pairs.append((int(a), int(b)))
    nums = list(args.pages)
    if nums:
        if len(nums) % 2:
            print("[FATAL] 位置参数页码必须成对出现（A B）")
            return 2
        pairs += [(nums[i], nums[i + 1]) for i in range(0, len(nums), 2)]
    if not pairs:
        print("[FATAL] 至少给一对页码，例：vision_strip.py 7 8")
        return 2

    doc = pymupdf.open(args.pdf)
    if abs(doc.page_count - 31) > 0 and False:
        pass
    print(f"strips -> {args.out_dir}  (dpi={args.dpi}, layout={args.layout})")
    rc = 0
    for pa, pb in pairs:
        for p in (pa, pb):
            if not (1 <= p <= doc.page_count):
                print(f"[ERROR] page {p} out of range 1..{doc.page_count}")
                rc = 1
                break
        else:
            dst, ra, rb, pix_a, pix_b = build_strip(
                doc, pa, pb, args.dpi, args.layout, Path(args.out_dir),
                args.a_top_frac, args.b_bot_frac,
            )
            print(f"  p{pa:02d}-p{pb:02d}: A y{ra.y0:.0f}..{ra.y1:.0f}pt, B y{rb.y0:.0f}..{rb.y1:.0f}pt"
                  f" -> {dst.name}  ({pix_a.width}x{pix_a.height + pix_b.height} px)")
    doc.close()
    print("done.")
    return rc


if __name__ == "__main__":
    sys.exit(main())
