# -*- coding: utf-8 -*-
"""跨页表格合并。

hi_res 会把同一张跨页表格切成两个独立 Table：
- 前页部分：有表头，但底部被页边截断；
- 后页部分：从页顶开始，把运行页眉吞进首行，且无表头。

这里做纯后处理：识别续表（其顶部坐标落在页眉区），剥离它吞入的运行页眉行，
把数据行合并回前页表格，并在 metadata 上标记跨页关系。

不删元素、不改变 hi_res 主链路，只在 correct_table_text 之后对 ElementData 修正。
"""
from __future__ import annotations

import re
from collections import defaultdict
from typing import Any

from ..models.document import ElementData
from ..utils.logger import get_logger

log = get_logger(__name__)

# 匹配 <tr ...> ... </tr>（tr 上一般无属性，属性都挂在 td/th 上）
_TR_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S | re.I)
# 去标签用（取单元格纯文本）
_TAG_RE = re.compile(r"<[^>]+>")


def _normalize(text: str | None) -> str:
    """去掉所有空白，用于页眉文本匹配（OCR 空格不稳定）。"""
    return re.sub(r"\s+", "", text or "")


def _strip_tags(html_fragment: str) -> str:
    return _TAG_RE.sub("", html_fragment or "")


def _rows_from_html(text_as_html: str | None) -> list[str]:
    """从 text_as_html 提取 <tr> 内部片段（含 td/th 及属性）。"""
    return _TR_RE.findall(text_as_html or "")


def _build_html(rows: list[str]) -> str:
    body = "".join(f"<tr>{row}</tr>" for row in rows)
    return f"<html><body><table>{body}</table></body></html>"


def _table_top_ratio(e: ElementData) -> float | None:
    """表格顶部 y / 布局高度，用于判断是否从页顶开始（续表特征）。"""
    if not e.coordinates or not e.coordinates.get("points"):
        return None
    layout_h = float(e.coordinates.get("layout_height") or 1)
    ys = [float(p[1]) for p in e.coordinates["points"]]
    return min(ys) / layout_h


def _table_bottom_ratio(e: ElementData) -> float:
    """表格底部 y / 布局高度，用于判断前页表格是否贴底（被截断）。"""
    layout_h = float((e.coordinates or {}).get("layout_height") or 1)
    ys = [float(p[1]) for p in (e.coordinates or {}).get("points", [])]
    return max(ys) / layout_h if ys else 0.0


def _detect_running_headers(
    elements: list[ElementData],
    header_zone_ratio: float,
    min_pages: int,
) -> set[str]:
    """
    收集页眉区域内重复出现的文本（normalized）。

    当某段文本出现在不少于 min_pages 个不同页面时，
    将其识别为运行页眉（Running Header）。

    Parameters:
        elements: PDF 解析出来的所有元素。
        header_zone_ratio: 页眉区域占页面高度的比例。
        min_pages: 至少出现在多少个不同页面才认为是运行页眉。

    Returns:
        set[str]: 识别出的运行页眉文本集合。
    """
    pages: dict[str, set[int]] = defaultdict(set)
    for e in elements:
        if e.category not in ("Header", "Title", "NarrativeText", "UncategorizedText"):
            continue
        if e.page_number is None or not e.coordinates or not e.coordinates.get("points"):
            continue
        top_ratio = _table_top_ratio(e)
        if top_ratio is None or top_ratio > header_zone_ratio:
            continue
        txt = _normalize(e.text)
        if len(txt) >= 4:
            pages[txt].add(e.page_number)
    return {txt for txt, page_set in pages.items() if len(page_set) >= min_pages}


def _strip_header_rows(
    rows: list[str],
    text_lines: list[str],
    running_headers: set[str],
) -> tuple[list[str], list[str], bool]:
    """剥离首部运行页眉行，返回 (剩余行, 剩余文本行, 是否剥过)。"""
    had_header = False

    while len(rows) > 1:
        if _normalize(_strip_tags(rows[0])) in running_headers:
            rows = rows[1:]
            had_header = True
        else:
            break

    while len(text_lines) > 1:
        if _normalize(text_lines[0]) in running_headers:
            text_lines = text_lines[1:]
            had_header = True
        else:
            break

    return rows, text_lines, had_header


def _merge_into(
    prev: ElementData,
    cont: ElementData,
    running_headers: set[str],
    stats: dict[str, int],
) -> None:
    cont_rows = _rows_from_html(cont.text_as_html)
    cont_text_lines = (cont.text or "").splitlines()
    cont_rows, cont_text_lines, had_header = _strip_header_rows(
        cont_rows, cont_text_lines, running_headers
    )

    # 合并 HTML
    prev_rows = _rows_from_html(prev.text_as_html)
    merged_html = _build_html(prev_rows + cont_rows)
    prev.text_as_html = merged_html
    prev.metadata = dict(prev.metadata)
    prev.metadata["text_as_html"] = merged_html

    # 合并 text（扁平文本按页拼接）
    merged_text = (prev.text or "").rstrip()
    cont_text = "\n".join(cont_text_lines).strip()
    if cont_text:
        merged_text = (merged_text + "\n" + cont_text).strip()
    prev.text = merged_text

    # 标记前页表格
    prev.metadata["cross_page"] = True
    prev.metadata["page_end"] = cont.page_number
    prev.metadata.setdefault("merged_from", []).append(cont.element_id)

    # 标记续表
    cont.metadata = dict(cont.metadata)
    cont.metadata["is_continuation"] = True
    cont.metadata["continuation_of"] = prev.element_id
    cont.metadata["merged_into"] = prev.element_id
    if had_header:
        cont.metadata["header_removed"] = True
        stats["stripped_headers"] += 1

    stats["merged"] += 1
    log.info(
        "跨页表格合并: %s (p%d) <- %s (p%d)",
        prev.element_id, prev.page_number, cont.element_id, cont.page_number,
    )


def merge_cross_page_tables(
    elements: list[ElementData],
    enabled: bool = True,
    header_zone_ratio: float = 0.10,
    near_bottom_ratio: float = 0.85,
    min_header_pages: int = 3,
) -> tuple[list[ElementData], dict[str, Any]]:
    """合并跨页表格，返回 (处理后的元素列表, 统计)。

    判定续表需同时满足：
    1. 该 Table 顶部落在页眉区（top_ratio <= header_zone_ratio，即从页顶开始）；
    2. 上一页存在一个贴底的 Table（bottom_ratio >= near_bottom_ratio，即被截断）。
    命中后把续表数据行合并进上一页表格，并剥离续表吞入的运行页眉行。

    Parameters：
        elements: PDF 解析出来的所有元素。
        enabled: 是否启用跨页表格合并。
        header_zone_ratio: 页眉区域占页面高度的比例。
        near_bottom_ratio: 贴底比例阈值。
        min_header_pages: 运行页眉出现的最小页面数。

    Returns:
        list[ElementData]: 处理后的元素列表。
        dict[str, Any]: 统计信息，包含合并的跨页表格数和剥离的运行页眉行数。
    """
    if not enabled:
        return elements, {"merged": 0, "stripped_headers": 0}
    #running_headers用于记录运行页眉文本集合
    running_headers = _detect_running_headers(elements, header_zone_ratio, min_header_pages)

    tables_by_page: dict[int, list[ElementData]] = defaultdict(list)
    for e in elements:
        if e.category == "Table" and e.page_number is not None:
            tables_by_page[e.page_number].append(e)

    stats: dict[str, int] = {"merged": 0, "stripped_headers": 0}

    for page_no in sorted(tables_by_page):
        for cont in tables_by_page[page_no]:
            top_ratio = _table_top_ratio(cont)
            if top_ratio is None or top_ratio > header_zone_ratio:
                continue  # 非续表
            prev_tables = tables_by_page.get(page_no - 1)
            if not prev_tables:
                continue
            # 上一页贴底的那个表格作为被续表格
            prev = max(prev_tables, key=_table_bottom_ratio)
            if _table_bottom_ratio(prev) < near_bottom_ratio:
                continue
            _merge_into(prev, cont, running_headers, stats)

    return elements, stats
