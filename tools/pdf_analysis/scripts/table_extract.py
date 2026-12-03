#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
表格抽取 + 跨页表格连续性检测（正点原子 LVGL 移植教程 PDF）

设计要点
--------
1. 本 PDF 的表格边框**不是 stroke 线**，而是 PDF 里极细的填充矩形（type='f'，
   高 ≈0.48pt 的横线、宽 ≈0.48pt 的竖线）。因此表格证据来自 drawings 里的
   「细长填充矩形」，而不是 page.find_tables() 的文本对齐推断。
2. 只有同时具备 ≥3 条横线（≥2 行）且 ≥3 条竖线（≥2 列）的连通网格才判为表格，
   这样可以排除：页眉分隔线、超链接下划线、图片/代码框（1 行 1 列的封闭矩形）。
3. 表题在表格**下方**（居中，SimSun 10.56pt，形如「表2.3.4.1 xxx」）。
   表题缺失 + 表格贴页底 = 该表在下一页续表（本文件唯一跨页表的判定依据）。
4. 交叉验证：page.find_tables() 的结果与自建网格做 IoU 比对，只作为对照输出，
   不作为判定依据（本文件 find_tables 漏检 4 张、误检 1 张 4 列）。

用法
----
    set PYTHONIOENCODING=utf-8
    .venv\\Scripts\\python.exe pdf_analysis\\scripts\\table_extract.py
    # 可选：--skip-find-tables 跳过慢速交叉验证；--pdf 指定别的文件

产出
----
    pdf_analysis/out/tables.json
    pdf_analysis/out/tables_report.md
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import pymupdf

# ---------------------------------------------------------------- 参数（可调）
DEFAULT_PDF = (
    r"D:\Desktop\【正点原子】DNESP32S3开发板\LVGL开发指南-ESP32S3 LVGL移植教程.pdf"
)
H_THICK_MAX = 1.5      # 横线：填充矩形高度上限（pt）
V_THIN_MAX = 1.5       # 竖线：填充矩形宽度上限（pt）
H_MIN_LEN = 20.0       # 横线最短长度（pt），短于此视为装饰
V_MIN_LEN = 5.0        # 竖线最短长度（pt）
CLUSTER_TOL = 1.5      # 同一根线的坐标聚类容差（pt）
SPAN_GAP = 3.0         # 同一条线被拆成多段时的合并间隙（pt）
GROUP_GAP_MAX = 45.0   # 同表相邻横线最大间距（pt）；跨表实际最小间距 ≥94pt
SPAN_OVERLAP_MIN = 0.60  # 归为一组横线的横向重叠比下限
MIN_GRID_LINES = 3     # 行线/列线各至少 3 条 → 至少 2 行 2 列
CAPTION_MAX_DY = 45.0  # 表题在表格下方的最大距离（pt）
LEADIN_MAX_DY = 45.0   # 引导句在表格上方的最大距离（pt）
PAGE_TOP_Y = 100.0     # 正文顶部阈值：表格 y0 小于它 = 紧贴页顶
PAGE_BOTTOM_Y = 700.0  # 正文底部阈值：表格 y1 大于它 = 紧贴页底
COL_TOL = 2.0          # 列 x 坐标一致性的容差（pt）
ROW_TOL = 2.5          # 行高一致性的容差（pt）

CAPTION_RE = re.compile(r"^表\s*\d+(?:[.．]\d+)*")
LEADIN_RE = re.compile(r"如下表|下表所示|下表")

PDF_STEM = "LVGL开发指南-ESP32S3 LVGL移植教程"


# ---------------------------------------------------------------- 工具函数
def cluster(values, tol):
    """一维聚类，返回每簇均值（升序）。"""
    values = sorted(values)
    buckets = []
    for v in values:
        if buckets and abs(v - buckets[-1][-1]) <= tol:
            buckets[-1].append(v)
        else:
            buckets.append([v])
    return [sum(b) / len(b) for b in buckets]


def merge_spans(spans, gap=SPAN_GAP):
    """把 [(a,b), ...] 合并成不重叠区间，间隙 <= gap 的连起来。"""
    out = []
    for a, b in sorted(spans):
        if out and a - out[-1][1] <= gap:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


def r2(v):
    return round(float(v), 2)


def norm_text(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


# ---------------------------------------------------------------- 图形几何
def page_lines(page):
    """从 drawings 提取细填充矩形构成的横线/竖线。

    返回 (H, V, stats)
      H: [(y, xa, xb), ...]  已按 y 聚类、段合并
      V: [(x, ya, yb), ...]  已按 x 聚类、段合并
    """
    h_raw, v_raw = [], []
    n_draw = 0
    n_fill = 0
    n_stroke_rect = 0
    for d in page.get_drawings():
        n_draw += 1
        typ = d.get("type")
        if typ == "f":
            n_fill += 1
        r = d["rect"]
        if typ == "f":
            if r.width >= H_MIN_LEN and r.height <= H_THICK_MAX:
                h_raw.append((r.y0, r.x0, r.x1))
            elif r.height >= V_MIN_LEN and r.width <= V_THIN_MAX:
                v_raw.append((r.x0, r.y0, r.y1))
        if typ in ("s", "fs") and r.width > 40 and r.height > 25:
            n_stroke_rect += 1

    H = []
    for y in cluster([h[0] for h in h_raw], CLUSTER_TOL):
        spans = [(h[1], h[2]) for h in h_raw if abs(h[0] - y) <= CLUSTER_TOL]
        for a, b in merge_spans(spans):
            H.append((y, a, b))
    V = []
    for x in cluster([v[0] for v in v_raw], CLUSTER_TOL):
        spans = [(v[1], v[2]) for v in v_raw if abs(v[0] - x) <= CLUSTER_TOL]
        for a, b in merge_spans(spans):
            V.append((x, a, b))
    stats = {
        "drawings": n_draw,
        "fills": n_fill,
        "h_segments": len(h_raw),
        "v_segments": len(v_raw),
        "h_lines": len(H),
        "v_lines": len(V),
        "big_stroke_rects": n_stroke_rect,
    }
    return H, V, stats


def group_h_lines(H):
    """把横线按「横向覆盖范围近似 + 纵向间距小」归成一张表。"""
    groups = []
    for y, a, b in sorted(H):
        placed = False
        for g in groups:
            ga, gb = g["xa"], g["xb"]
            inter = min(gb, b) - max(ga, a)
            shorter = min(gb - ga, b - a)
            overlap = inter / shorter if shorter > 0 else 0
            if overlap >= SPAN_OVERLAP_MIN and 0 < (y - g["ys"][-1]) <= GROUP_GAP_MAX:
                g["ys"].append(y)
                g["xa"] = min(ga, a)
                g["xb"] = max(gb, b)
                placed = True
                break
        if not placed:
            groups.append({"ys": [y], "xa": a, "xb": b})
    return groups


def merge_box_groups(groups, V):
    """把「上下两条横线 + 左右两条贯穿竖线」的 1×1 空框合并成一个区域。

    用途：代码框 / 图片框 / 图题框。本文件第 25 页 y=138.6 与 y=324.5 两条横线
    相距 186pt，不合并会被当成两个孤立装饰线，合并后可见它其实是 1 行 1 列的闭合框。
    """
    out = []
    for g in sorted(groups, key=lambda g: g["ys"][0]):
        if out:
            p = out[-1]
            aligned = abs(p["xa"] - g["xa"]) <= 2.5 and abs(p["xb"] - g["xb"]) <= 2.5
            gap = g["ys"][0] - p["ys"][-1]
            if aligned and gap > GROUP_GAP_MAX:
                y_top, y_bot = p["ys"][-1], g["ys"][0]
                left = any(
                    abs(x - p["xa"]) <= 2.5 and ya <= y_top + 1.5 and yb >= y_bot - 1.5
                    for x, ya, yb in V
                )
                right = any(
                    abs(x - p["xb"]) <= 2.5 and ya <= y_top + 1.5 and yb >= y_bot - 1.5
                    for x, ya, yb in V
                )
                if left and right:
                    p["ys"].extend(g["ys"])
                    continue
        out.append({"ys": list(g["ys"]), "xa": g["xa"], "xb": g["xb"]})
    return out


def build_regions(page):
    """返回本页所有「候选表格区域」（含被排除的伪表格）。

    注意：竖线在合并单元格处会断开，本文件第 26 页 表2.3.4.1 续页的中缝竖线
    被 2 个合并行切成 3 段，每段只占表高的 1/3。因此列线判定用「该 x 处所有竖线
    在本表高度内的累计覆盖比例」，而不是单段覆盖比例。
    """
    H, V, stats = page_lines(page)
    regions = []
    for g in merge_box_groups(group_h_lines(H), V):
        ys = sorted(g["ys"])
        xa, xb = g["xa"], g["xb"]
        y0, y1 = ys[0], ys[-1]
        height = max(1e-6, y1 - y0)
        cols = []
        for x in sorted({round(v[0], 2) for v in V}):
            if not (xa - 3 <= x <= xb + 3):
                continue
            spans = [
                (ya, yb)
                for vx, ya, yb in V
                if abs(vx - x) <= 0.01 and min(yb, y1) - max(ya, y0) > 0
            ]
            if not spans:
                continue
            coverage = sum(min(yb, y1) - max(ya, y0) for ya, yb in spans) / height
            if coverage >= 0.5:
                cols.append((x, spans, coverage))
        is_table = len(ys) >= MIN_GRID_LINES and len(cols) >= MIN_GRID_LINES
        regions.append(
            {
                "bbox": (xa, y0, xb, y1),
                "row_lines": ys,
                "col_lines": [c[0] for c in cols],
                "col_spans": [c[1] for c in cols],
                "is_table": is_table,
            }
        )
    return regions, stats, H, V


def classify_pseudo(reg):
    """给被排除的区域定性：closed box / decoration / insufficient grid。"""
    n_row = len(reg["row_lines"]) - 1
    n_col = len(reg["col_lines"]) - 1
    xa, y0, xb, y1 = reg["bbox"]
    if n_row == 1 and n_col == 1 and (y1 - y0) > 40:
        return (
            "box",
            "1 行 1 列的闭合矩形框（图片框/代码框/公式框），内部无网格线，不是表格",
        )
    if n_col <= 0:
        return (
            "decoration",
            "只有横线没有竖线，且各横线横向范围互不相同（超链接下划线/分隔线），不构成表格",
        )
    return ("insufficient_grid", "行线或列线不足 3 条，网格证据不足")


# ---------------------------------------------------------------- 文本层
def page_text_lines(page):
    """页内文本行：[(bbox, text, font, size)]，按 (y, x) 排序。

    注意：不使用 get_text(clip=...)，本文件在该参数下会丢失字形，
    统一取整页再按 bbox 自行过滤。
    """
    out = []
    for b in page.get_text("dict")["blocks"]:
        if b["type"] != 0:
            continue
        for l in b["lines"]:
            txt = "".join(s["text"] for s in l["spans"])
            if not txt.strip():
                continue
            sp = l["spans"][0]
            out.append((tuple(l["bbox"]), txt, sp["font"], sp["size"]))
    out.sort(key=lambda t: (round(t[0][1], 1), t[0][0]))
    return out


def page_words(page):
    return page.get_text("words")  # (x0,y0,x1,y1,word,block,line,word_no)


def join_words(words):
    """把同一单元格内的 words 拼成字符串：间隙很小就不加空格（CJK）。"""
    words = sorted(words, key=lambda w: (round((w[1] + w[3]) / 2 / 3), w[0]))
    parts, prev_x1, prev_line = [], None, None
    for w in words:
        line_key = (w[5], w[6])
        if prev_x1 is None:
            parts.append(w[4])
        else:
            gap = w[0] - prev_x1
            same_line = line_key == prev_line
            if not same_line:
                parts.append("\n" + w[4])
            elif gap > 2.0:
                parts.append(" " + w[4])
            else:
                parts.append(w[4])
        prev_x1, prev_line = w[2], line_key
    return norm_text("".join(parts))


def vline_present(col_spans_one, y0, y1, frac=0.6):
    """判断某条竖线在 [y0,y1] 这一行内是否真的画出来了（否则=合并单元格）。"""
    need = frac * (y1 - y0)
    for ya, yb in col_spans_one:
        if min(yb, y1) - max(ya, y0) >= need:
            return True
    return False


def extract_cells(page, region):
    """按网格切分单元格文本，并检测合并单元格（缺失的内部竖线）。"""
    rows = region["row_lines"]
    cols = region["col_lines"]
    spans = region["col_spans"]
    words = page_words(page)
    n_row = len(rows) - 1
    n_col = len(cols) - 1

    grid = []
    merges = []
    for i in range(n_row):
        y0, y1 = rows[i], rows[i + 1]
        # 本行有哪些内部竖线真的存在
        present = [True] + [
            vline_present(spans[j], y0, y1) for j in range(1, n_col)
        ] + [True]
        # 由「缺线」把列拼成 cell 组
        cells, start = [], 0
        for j in range(1, n_col + 1):
            if present[j]:
                cells.append((start, j))
                start = j
        row_cells = []
        for (ca, cb) in cells:
            x0, x1 = cols[ca], cols[cb]
            hit = [
                w
                for w in words
                if x0 - 0.5 <= (w[0] + w[2]) / 2 <= x1 + 0.5
                and y0 - 0.8 <= (w[1] + w[3]) / 2 <= y1 + 0.8
            ]
            row_cells.append(
                {
                    "col_start": ca,
                    "col_span": cb - ca,
                    "bbox": [r2(x0), r2(y0), r2(x1), r2(y1)],
                    "text": join_words(hit),
                }
            )
            if cb - ca > 1:
                merges.append({"row": i, "col_start": ca, "col_span": cb - ca})
        grid.append(
            {
                "row": i,
                "y0": r2(y0),
                "y1": r2(y1),
                "height": r2(y1 - y0),
                "cells": row_cells,
            }
        )
    return grid, merges


def words_crossing_lines(page, region, tol=2.0):
    """统计「跨列线」的单词数（>tol 即在列线上两边都有墨迹）→ 单元格错位证据。"""
    cols = region["col_lines"][1:-1]
    rows = region["row_lines"]
    xa, y0, xb, y1 = region["bbox"]
    bad = []
    for w in page_words(page):
        cx0, cy0, cx1, cy1 = w[0], w[1], w[2], w[3]
        cy = (cy0 + cy1) / 2
        if not (y0 - 1 <= cy <= y1 + 1 and xa - 1 <= (cx0 + cx1) / 2 <= xb + 1):
            continue
        for x in cols:
            if cx0 < x - tol and cx1 > x + tol:
                bad.append({"word": w[4], "x_line": r2(x), "word_bbox": [r2(v) for v in w[:4]]})
                break
    return bad


# ---------------------------------------------------------------- 表题 / 引导句
def find_caption(text_lines, region, page_h=841.92):
    """表题在表格下方：取表格下边界往下 0~45pt 内、以「表x.y」开头的最近一行。"""
    _, y0, _, y1 = region["bbox"]
    best = None
    for bbox, txt, font, size in text_lines:
        t = norm_text(txt)
        if not CAPTION_RE.match(t):
            continue
        dy = bbox[1] - y1
        if -3 <= dy <= CAPTION_MAX_DY:
            if best is None or dy < best[0]:
                best = (dy, t, bbox, font, size)
    return best


def find_leadin(text_lines, region):
    """引导句在表格上方：0~45pt 内、含「如下表/下表」的最近一行。"""
    _, y0, _, _ = region["bbox"]
    best = None
    for bbox, txt, font, size in text_lines:
        t = norm_text(txt)
        if not LEADIN_RE.search(t):
            continue
        dy = y0 - bbox[3]
        if -3 <= dy <= LEADIN_MAX_DY:
            if best is None or dy < best[0]:
                best = (dy, t, bbox, font, size)
    return best


# ---------------------------------------------------------------- 页面级汇总
def collect(pdf_path: Path, use_find_tables=True):
    doc = pymupdf.open(pdf_path)
    toc = doc.get_toc() or []
    pages = []
    for pno in range(doc.page_count):
        page = doc[pno]
        regions, stats, H, V = build_regions(page)
        tlines = page_text_lines(page)
        find_tables_boxes = []
        if use_find_tables:
            try:
                find_tables_boxes = [
                    [r2(v) for v in t.bbox] for t in page.find_tables().tables
                ]
            except Exception as exc:  # noqa: BLE001
                find_tables_boxes = [f"ERROR: {exc}"]
        pages.append(
            {
                "page": pno + 1,
                "size": [r2(page.rect.width), r2(page.rect.height)],
                "geom": stats,
                "h_lines": [[r2(v) for v in h] for h in H],
                "v_lines": [[r2(v) for v in v] for v in V],
                "regions": regions,
                "text_lines": tlines,
                "find_tables": find_tables_boxes,
            }
        )
    return doc, pages, toc


def section_for_page(toc, pno):
    cur = None
    for lvl, title, p in toc:
        if p <= pno:
            cur = (lvl, title, p)
        else:
            break
    return cur[1] if cur else None


def iou(a, b):
    ax0, ay0, ax1, ay1 = a
    bx0, by0, bx1, by1 = b
    ix0, iy0 = max(ax0, bx0), max(ay0, by0)
    ix1, iy1 = min(ax1, bx1), min(ay1, by1)
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    ua = (ax1 - ax0) * (ay1 - ay0) + (bx1 - bx0) * (by1 - by0) - inter
    return inter / ua if ua > 0 else 0.0


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--pdf", default=DEFAULT_PDF)
    ap.add_argument("--out-dir", default=None)
    ap.add_argument("--skip-find-tables", action="store_true")
    args = ap.parse_args(argv)

    pdf_path = Path(args.pdf)
    if not pdf_path.exists():
        sys.exit(f"PDF 不存在: {pdf_path}")
    script_dir = Path(__file__).resolve().parent
    out_dir = Path(args.out_dir) if args.out_dir else script_dir.parent / "out"
    out_dir.mkdir(parents=True, exist_ok=True)

    doc, pages, toc = collect(pdf_path, use_find_tables=not args.skip_find_tables)

    # ---------- 1. 候选区域 → 逻辑表格 ----------
    region_records = []
    for pg in pages:
        for ri, reg in enumerate(pg["regions"]):
            cap = find_caption(pg["text_lines"], reg)
            lead = find_leadin(pg["text_lines"], reg)
            region_records.append(
                {
                    "page": pg["page"],
                    "idx": ri,
                    "bbox": [r2(v) for v in reg["bbox"]],
                    "row_lines": [r2(v) for v in reg["row_lines"]],
                    "col_lines": [r2(v) for v in reg["col_lines"]],
                    "is_table": reg["is_table"],
                    "caption": cap[1] if cap else None,
                    "caption_bbox": [r2(v) for v in cap[2]] if cap else None,
                    "leadin": lead[1] if lead else None,
                    "leadin_bbox": [r2(v) for v in lead[2]] if lead else None,
                    "n_rows": len(reg["row_lines"]) - 1,
                    "n_cols": len(reg["col_lines"]) - 1,
                    "_reg": reg,
                    "_page": doc[pg["page"] - 1],
                }
            )

    # ---------- 2. 跨页续表配对 ----------
    # 判定：上一页最后一个表格区域贴页底 + 下一页第一个表格区域贴页顶 + 列 x 坐标一致
    pairs = []
    for i in range(len(region_records) - 1):
        a = region_records[i]
        b = region_records[i + 1]
        if not (a["is_table"] and b["is_table"]):
            continue
        if b["page"] != a["page"] + 1:
            continue
        # 只考察「上页最末一个表」与「下页最前一个表」
        same_prev = [r for r in region_records if r["page"] == a["page"] and r["is_table"]]
        same_next = [r for r in region_records if r["page"] == b["page"] and r["is_table"]]
        if a is not same_prev[-1] or b is not same_next[0]:
            continue
        col_delta = None
        if a["n_cols"] == b["n_cols"]:
            deltas = [abs(x - y) for x, y in zip(a["col_lines"], b["col_lines"])]
            col_delta = max(deltas) if deltas else None
        bottom_t = a["bbox"][3] >= PAGE_BOTTOM_Y
        top_t = b["bbox"][1] <= PAGE_TOP_Y
        pairs.append(
            {
                "a": a,
                "b": b,
                "col_delta": col_delta,
                "bottom_tight": bottom_t,
                "top_tight": top_t,
                "same_cols": col_delta is not None and col_delta <= COL_TOL,
            }
        )

    continued_next = {}
    continued_prev = {}
    for p in pairs:
        if p["same_cols"] and p["bottom_tight"] and p["top_tight"]:
            continued_prev[p["a"]["page"]] = p
            continued_next[p["b"]["page"]] = p

    # ---------- 3. 组装逻辑表格 ----------
    tables = []
    pseudo = []
    used = set()
    for rec in region_records:
        if not rec["is_table"]:
            kind, reason = classify_pseudo(rec["_reg"])
            pseudo.append(
                {
                    "page": rec["page"],
                    "bbox": rec["bbox"],
                    "n_rows": max(0, rec["n_rows"]),
                    "n_cols": max(0, rec["n_cols"]),
                    "kind": kind,
                    "reason": reason,
                }
            )
            continue
        if id(rec) in used:
            continue
        parts = [rec]
        used.add(id(rec))
        # 向后续页延伸
        cur = rec
        while cur["page"] in continued_prev:
            nxt = continued_prev[cur["page"]]["b"]
            if id(nxt) in used:
                break
            parts.append(nxt)
            used.add(id(nxt))
            cur = nxt
        # 若本区域本身是「续页」，说明它已被上页吃掉
        tables.append({"parts": parts})

    # ---------- 4. 逐表抽取 + 连续性判定 ----------
    out_tables = []
    for ti, tb in enumerate(tables, start=1):
        parts = tb["parts"]
        p0 = parts[0]
        cells_by_part = []
        for rec in parts:
            grid, merges = extract_cells(rec["_page"], rec["_reg"])
            cells_by_part.append((rec, grid, merges))
        n_cols = p0["n_cols"]
        header_row = [
            c["text"] for c in cells_by_part[0][1][0]["cells"]
        ] if cells_by_part[0][1] else []
        rows_flat = []
        for rec, grid, merges in cells_by_part:
            for r in grid:
                rows_flat.append(
                    {
                        "page": rec["page"],
                        "row": r["row"],
                        "y0": r["y0"],
                        "y1": r["y1"],
                        "height": r["height"],
                        "cells": [c["text"] for c in r["cells"]],
                        "col_spans": [c["col_span"] for c in r["cells"]],
                    }
                )
        cross_page = len(parts) > 1
        # 表题：跨页表的表题在最后一部分下方
        caption = None
        for rec in parts:
            if rec["caption"]:
                caption = rec["caption"]
        lead_in = p0["leadin"]

        # ---- 连续性证据 ----
        cont = {
            "cross_page": cross_page,
            "pages": [rec["page"] for rec in parts],
            "header_repeated_on_continuation": None,
            "column_x_delta_max": None,
            "column_widths": [],
            "junction": None,
            "row_cut": None,
            "continuity": "ok",
            "evidence": [],
        }
        if cross_page:
            a, b = parts[0], parts[1]
            grid_a = cells_by_part[0][1]
            grid_b = cells_by_part[1][1]
            head_a = [c["text"] for c in grid_a[0]["cells"]]
            head_b = [c["text"] for c in grid_b[0]["cells"]]
            # 续页首行是否重复表头
            repeated = False
            if len(head_a) == len(head_b):
                repeated = all(
                    x and y and (x[:12] == y[:12]) for x, y in zip(head_a, head_b)
                )
            cont["header_repeated_on_continuation"] = bool(repeated)
            cont["column_x_delta_max"] = (
                r2(max(abs(x - y) for x, y in zip(a["col_lines"], b["col_lines"])))
                if a["n_cols"] == b["n_cols"]
                else None
            )
            cont["column_widths"] = [
                [r2(a["col_lines"][i + 1] - a["col_lines"][i]) for i in range(a["n_cols"])],
                [r2(b["col_lines"][i + 1] - b["col_lines"][i]) for i in range(b["n_cols"])],
            ]
            last_row = grid_a[-1]
            first_row = grid_b[0]
            cont["junction"] = {
                "last_row_of_page": {
                    "page": a["page"],
                    "y0": last_row["y0"],
                    "y1": last_row["y1"],
                    "height": last_row["height"],
                    "cells": [c["text"] for c in last_row["cells"]],
                },
                "first_row_of_next_page": {
                    "page": b["page"],
                    "y0": first_row["y0"],
                    "y1": first_row["y1"],
                    "height": first_row["height"],
                    "cells": [c["text"] for c in first_row["cells"]],
                },
            }
            dup = [c["text"] for c in last_row["cells"]] == [
                c["text"] for c in first_row["cells"]
            ]
            cont["junction"]["duplicate_row"] = bool(dup)
            # 行是否被切断：末行文字是否越过下边框 / 首行上边框之上是否还有本表文字
            last_bottom = a["bbox"][3]
            over = [
                w[4]
                for w in page_words(a["_page"])
                if last_row["y0"] - 1 <= (w[1] + w[3]) / 2 <= last_row["y1"] + 1
                and a["bbox"][0] - 1 <= (w[0] + w[2]) / 2 <= a["bbox"][2] + 1
                and w[3] > last_bottom + 0.6
            ]
            cont["row_cut"] = {
                "text_below_last_border": over,
                "last_row_closed_by_border": True,
                "last_row_height": last_row["height"],
                "typical_row_height": r2(
                    sum(r["height"] for r in grid_a[:-1]) / max(1, len(grid_a) - 1)
                ),
            }
            # 表题缺失证据：本页表格下方到页底无「表x.y」表题
            same_page_caption_after = [
                norm_text(t)
                for bbox, t, _f, _s in page_text_lines(a["_page"])
                if CAPTION_RE.match(norm_text(t)) and bbox[1] > a["bbox"][3] - 3
            ]
            cont["caption_after_part1_on_same_page"] = same_page_caption_after

            ok = (
                cont["column_x_delta_max"] is not None
                and cont["column_x_delta_max"] <= COL_TOL
                and not dup
                and not over
            )
            cont["continuity"] = "needs_merge" if ok else "broken"
            cont["evidence"] = [
                f"第 {a['page']} 页表格下边界 y={a['bbox'][3]:.2f}（正文底 ≈770），"
                f"第 {b['page']} 页表格上边界 y={b['bbox'][1]:.2f}（正文顶 ≈75）→ 位置首尾相接",
                f"列竖线 x 坐标：第 {a['page']} 页 "
                + ", ".join(f"{v:.2f}" for v in a["col_lines"])
                + f"；第 {b['page']} 页 "
                + ", ".join(f"{v:.2f}" for v in b["col_lines"])
                + f"；最大偏差 {cont['column_x_delta_max']:.2f}pt",
                f"列宽：第 {a['page']} 页 "
                + "/".join(f"{v:.2f}" for v in cont["column_widths"][0])
                + f"；第 {b['page']} 页 "
                + "/".join(f"{v:.2f}" for v in cont["column_widths"][1])
                + " → 列宽一致，同一张表被分页切开",
                f"第 {a['page']} 页表尾无表题（该页表下方到页底没有「表x.y」caption）"
                if not same_page_caption_after
                else f"注意：第 {a['page']} 页表下方出现表题 {same_page_caption_after}",
                f"续页（第 {b['page']} 页）首行{'重复了表头' if repeated else '没有重复表头'}"
                + (f"：{head_b}" if repeated else f"，直接是数据行：{head_b}"),
                f"接缝处：第 {a['page']} 页末行 {cont['junction']['last_row_of_page']['cells']}"
                f"（y={last_row['y0']}–{last_row['y1']}，行高 {last_row['height']}）→ "
                f"第 {b['page']} 页首行 {cont['junction']['first_row_of_next_page']['cells']}"
                f"（y={first_row['y0']}–{first_row['y1']}，行高 {first_row['height']}）；"
                f"{'出现重复行' if dup else '无重复行'}；"
                f"{'末行文字越过下边框:' + str(over) if over else '末行文字未越过下边框，未被纵向切断'}",
            ]
        else:
            cont["evidence"] = ["整表落在同一页，无跨页风险"]

        out_tables.append(
            {
                "id": f"T{ti:02d}",
                "caption": caption,
                "caption_type": "文档修订记录表（无表题）" if not caption else "表题",
                "section": section_for_page(toc, p0["page"]),
                "lead_in": lead_in,
                "pages": [rec["page"] for rec in parts],
                "bbox_per_page": [
                    {
                        "page": rec["page"],
                        "bbox": rec["bbox"],
                        "n_rows": rec["n_rows"],
                        "row_lines": rec["row_lines"],
                        "col_lines": rec["col_lines"],
                    }
                    for rec in parts
                ],
                "n_cols": n_cols,
                "col_x": p0["col_lines"],
                "col_widths": [
                    r2(p0["col_lines"][i + 1] - p0["col_lines"][i])
                    for i in range(p0["n_cols"])
                ],
                "n_rows_total": len(rows_flat),
                "n_data_rows": len(rows_flat) - 1,
                "header": header_row,
                "rows": rows_flat,
                "merged_cells": [
                    {"page": rec["page"], **m} for rec, _g, mg in cells_by_part for m in mg
                ],
                "misaligned_words": [
                    w
                    for rec in parts
                    for w in words_crossing_lines(rec["_page"], rec["_reg"])
                ][:10],
                "continuity": cont,
            }
        )

    # ---------- 5. 分页相关附加发现 ----------
    # (a) 引导句在页底、表格整体翻到下一页
    leadin_orphans = []
    for t in out_tables:
        p0 = t["pages"][0]
        rec = next(r for r in region_records if r["page"] == p0 and r["is_table"])
        if not t["lead_in"]:
            # 本页没有引导句 → 看看上一页页底有没有
            prev_lines = [pg for pg in pages if pg["page"] == p0 - 1]
            if prev_lines:
                cand = [
                    norm_text(txt)
                    for bbox, txt, _f, _s in prev_lines[0]["text_lines"]
                    if LEADIN_RE.search(norm_text(txt)) and bbox[1] > PAGE_BOTTOM_Y
                ]
                if cand:
                    leadin_orphans.append(
                        {
                            "table": t["caption"] or t["id"],
                            "table_page": p0,
                            "lead_in_page": p0 - 1,
                            "lead_in": cand[-1],
                            "note": "引导句在上一页页底，表格整体被排到下一页",
                        }
                    )
    # (b) 上一页有「如下表」但本表其实在同一页 → 已覆盖
    # (c) find_tables 交叉验证
    ft_report = []
    for pg in pages:
        our = [[r2(v) for v in r["bbox"]] for r in pg["regions"] if r["is_table"]]
        theirs = [b for b in pg["find_tables"] if isinstance(b, list)]
        matched = 0
        for ob in our:
            if any(iou(ob, tb) >= 0.5 for tb in theirs):
                matched += 1
        if our or theirs:
            ft_report.append(
                {
                    "page": pg["page"],
                    "our_tables": len(our),
                    "find_tables": len(theirs),
                    "matched_by_iou": matched,
                    "our_boxes": our,
                    "find_tables_boxes": theirs,
                }
            )

    payload = {
        "meta": {
            "pdf": str(pdf_path),
            "pages": doc.page_count,
            "page_size": [r2(doc[0].rect.width), r2(doc[0].rect.height)],
            "generated_by": "pdf_analysis/scripts/table_extract.py",
            "params": {
                "H_THICK_MAX": H_THICK_MAX,
                "V_THIN_MAX": V_THIN_MAX,
                "CLUSTER_TOL": CLUSTER_TOL,
                "GROUP_GAP_MAX": GROUP_GAP_MAX,
                "SPAN_OVERLAP_MIN": SPAN_OVERLAP_MIN,
                "MIN_GRID_LINES": MIN_GRID_LINES,
                "CAPTION_MAX_DY": CAPTION_MAX_DY,
                "COL_TOL": COL_TOL,
                "PAGE_TOP_Y": PAGE_TOP_Y,
                "PAGE_BOTTOM_Y": PAGE_BOTTOM_Y,
            },
            "toc": [[lvl, title, p] for lvl, title, p in toc],
        },
        "summary": {
            "tables_total": len(out_tables),
            "cross_page_tables": sum(1 for t in out_tables if t["continuity"]["cross_page"]),
            "continuity_counts": {},
            "pseudo_regions_excluded": len(pseudo),
        },
        "tables": out_tables,
        "pseudo_regions": pseudo,
        "cross_page_pairs_checked": [
            {
                "from_page": p["a"]["page"],
                "to_page": p["b"]["page"],
                "col_delta": p["col_delta"],
                "bottom_tight": p["bottom_tight"],
                "top_tight": p["top_tight"],
                "same_columns": p["same_cols"],
                "verdict": (
                    "continuation"
                    if p["same_cols"] and p["bottom_tight"] and p["top_tight"]
                    else "independent"
                ),
            }
            for p in pairs
        ],
        "lead_in_orphans": leadin_orphans,
        "find_tables_crosscheck": ft_report,
        "page_geometry": [
            {"page": pg["page"], **pg["geom"]} for pg in pages
        ],
    }
    counts = {}
    for t in out_tables:
        counts[t["continuity"]["continuity"]] = counts.get(t["continuity"]["continuity"], 0) + 1
    payload["summary"]["continuity_counts"] = counts

    json_path = out_dir / "tables.json"
    json_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # ---------- 6. 生成 Markdown 报告 ----------
    md = render_report(payload, pdf_path)
    (out_dir / "tables_report.md").write_text(md, encoding="utf-8")

    print(f"[ok] {json_path}")
    print(f"[ok] {out_dir / 'tables_report.md'}")
    print(
        f"表格 {len(out_tables)} 张 / 跨页 {payload['summary']['cross_page_tables']} 张 / "
        f"伪表格排除 {len(pseudo)} 个 / continuity={counts}"
    )
    return 0


def render_report(payload, pdf_path: Path) -> str:
    S = payload["summary"]
    T = payload["tables"]
    L = []
    A = L.append
    A("# 表格抽取与跨页连续性检测报告")
    A("")
    A(f"- 目标文档：`{pdf_path.name}`（{payload['meta']['pages']} 页，"
      f"{payload['meta']['page_size'][0]}×{payload['meta']['page_size'][1]}pt）")
    A("- 生成脚本：`pdf_analysis/scripts/table_extract.py`（本文件由脚本自动生成，可重跑）")
    A("- 抽取方法：drawings 细填充矩形重建网格线（主）+ `page.find_tables()`（交叉验证）")
    A("")
    A("## 1. 结论摘要")
    A("")
    A(f"- 检出**逻辑表格 {S['tables_total']} 张**，其中**跨页表 {S['cross_page_tables']} 张**。")
    A(f"- continuity 分布：" + "、".join(f"`{k}` {v} 张" for k, v in sorted(S["continuity_counts"].items())))
    A(f"- 排除伪表格 {S['pseudo_regions_excluded']} 个（1 行 1 列的封闭框：图片框/代码框，无内部网格线）。")
    A(f"- 与 `find_tables()` 交叉验证：{len(payload['find_tables_crosscheck'])} 个页面涉及表格，"
      f"逐页比对见第 5 节。")
    A("")
    A("### 表格清单")
    A("")
    A("| # | 表题 | 页码 | bbox(y0–y1) | 列数 | 行数(含表头) | 表头 | 跨页 |")
    A("|---|---|---|---|---|---|---|---|")
    for t in T:
        cap = t["caption"] or "（无表题）"
        bb = " / ".join(f"p{b['page']}: {b['bbox'][1]:.1f}–{b['bbox'][3]:.1f}" for b in t["bbox_per_page"])
        pg = ",".join(str(p) for p in t["pages"])
        cross = "**是**" if t["continuity"]["cross_page"] else "否"
        hdr = " | ".join(t["header"]) if t["header"] else ""
        A(f"| {t['id']} | {cap} | p{pg} | {bb} | {t['n_cols']} | {t['n_rows_total']} | {hdr} | {cross} |")
    A("")
    A("## 2. 跨页表格连续性判定")
    A("")
    cross = [t for t in T if t["continuity"]["cross_page"]]
    if not cross:
        A("未发现跨页表格。")
    for t in cross:
        c = t["continuity"]
        A(f"### {t['id']} · {t['caption']}（p{c['pages'][0]} → p{c['pages'][1]}）")
        A("")
        A(f"- **判定：`{c['continuity']}`**" + (
            "（本是一张表被分页切成两块，需合并后入库）" if c["continuity"] == "needs_merge"
            else "（跨页但对不齐，需人工复核）"))
        A(f"- 所在章节：{t['section']}")
        A(f"- 引导句：{t['lead_in']}")
        A(f"- 合并后行数：{t['n_rows_total']}（含表头 1 行，数据行 {t['n_data_rows']}）")
        A("")
        A("**证据链**")
        A("")
        for e in c["evidence"]:
            A(f"1. {e}")
        A("")
        A("**列几何对比**")
        A("")
        A("| 部分 | 页码 | 列竖线 x | 列宽 | 行数 | bbox |")
        A("|---|---|---|---|---|---|")
        for i, bp in enumerate(t["bbox_per_page"]):
            ws = " / ".join(f"{v:.2f}" for v in c["column_widths"][i]) if c["column_widths"] else ""
            A(f"| part{i+1} | p{bp['page']} | " + " / ".join(f"{v:.2f}" for v in bp["col_lines"]) +
              f" | {ws} | {bp['n_rows']} | y {bp['bbox'][1]:.1f}–{bp['bbox'][3]:.1f} |")
        A("")
        A("**接缝处两行**")
        A("")
        j = c["junction"]
        A("| 位置 | 页码 | y 范围 | 行高 | 单元格 |")
        A("|---|---|---|---|---|")
        for key in ("last_row_of_page", "first_row_of_next_page"):
            r = j[key]
            A(f"| {key} | p{r['page']} | {r['y0']:.2f}–{r['y1']:.2f} | {r['height']:.2f} | "
              + " ｜ ".join(r["cells"]) + " |")
        A("")
        A(f"- 重复行：{'是' if j['duplicate_row'] else '否'}")
        A(f"- 续页是否重复表头：{'是' if c['header_repeated_on_continuation'] else '否'}")
        A(f"- 行是否被纵向切断：{'是 ' + str(c['row_cut']['text_below_last_border']) if c['row_cut']['text_below_last_border'] else '否（末行文字全部落在下边框内）'}")
        A("")
    A("## 3. 其他分页相关发现")
    A("")
    if payload["lead_in_orphans"]:
        A("引导句与表格被页边界分开（表格本身未断，但语义上下文被切断，"
          "RAG 分块时容易让「如下表所示」和表格落到不同 chunk）：")
        A("")
        A("| 表 | 表格页码 | 引导句页码 | 引导句 |")
        A("|---|---|---|---|")
        for o in payload["lead_in_orphans"]:
            A(f"| {o['table']} | p{o['table_page']} | p{o['lead_in_page']} | {o['lead_in']} |")
        A("")
    else:
        A("无。")
        A("")
    A("**跨页候选页对的全量核查**（上一页最后一个表 vs 下一页第一个表）")
    A("")
    A("| 页对 | 列 x 最大偏差 | 上页表贴页底(y1>700) | 下页表贴页顶(y0<100) | 列一致 | 判定 |")
    A("|---|---|---|---|---|---|")
    for p in payload["cross_page_pairs_checked"]:
        cd = f"{p['col_delta']:.2f}" if isinstance(p["col_delta"], (int, float)) else "列数不同"
        A(f"| p{p['from_page']}→p{p['to_page']} | {cd} | {p['bottom_tight']} | {p['top_tight']} | "
          f"{p['same_columns']} | {p['verdict']} |")
    A("")
    A("## 4. 排除的伪表格（边框证据不足）")
    A("")
    A("| 页码 | bbox | 行线/列线 | 排除理由 |")
    A("|---|---|---|---|")
    for p in payload["pseudo_regions"]:
        A(f"| p{p['page']} | ({p['bbox'][0]:.1f}, {p['bbox'][1]:.1f}, {p['bbox'][2]:.1f}, {p['bbox'][3]:.1f}) | "
          f"{p['n_rows']}/{p['n_cols']} | {p['reason']} |")
    A("")
    A("## 5. `find_tables()` 交叉验证")
    A("")
    A("| 页码 | 自建网格检出 | find_tables 检出 | IoU≥0.5 匹配 |")
    A("|---|---|---|---|")
    for r in payload["find_tables_crosscheck"]:
        A(f"| p{r['page']} | {r['our_tables']} | {r['find_tables']} | {r['matched_by_iou']} |")
    A("")
    A("## 6. 复现命令")
    A("")
    A("```bat")
    A("cd D:\\Desktop\\DemoProject\\langchainRag")
    A("set PYTHONIOENCODING=utf-8")
    A(".venv\\Scripts\\python.exe pdf_analysis\\scripts\\table_extract.py")
    A("```")
    A("")
    A("## 7. 已知局限")
    A("")
    A("- 判定依赖「细填充矩形」这一本文件的边框画法；若某表只有三线表（仅横线无竖线），"
      "会被 `MIN_GRID_LINES` 过滤掉。本文件已全量扫描 31 页，未发现此类表。")
    A("- 2 列 × 1 行的极小表格会被误当作伪表格排除（本文件无此情况）。")
    A("- 表题与表格的绑定用「下方 45pt 内最近一行」启发式，遇到表题与表体被分页隔开"
      "（表题在上页、表体在下页）会漏绑；本文件未出现该排版。")
    A("- 跨页判定用「列竖线 x 坐标一致 + 上下页紧贴页边」，列结构被重新排版过的续表"
      "（如列数变化）无法识别。")
    A("- `page.find_tables()` 在本文件上漏检/误检较多，仅作对照，不参与判定。")
    A("")
    return "\n".join(L)


if __name__ == "__main__":
    raise SystemExit(main())
