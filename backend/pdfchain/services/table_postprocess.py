# -*- coding: utf-8 -*-
"""表格后处理：目录误判修正 + 表格结构质量标记。

hi_res 的表格结构推断（infer_table_structure）对复杂表格效果不稳定，常见两类问题：

1. 目录（TOC）被误判为 Table —— 目录本质是"标题 + 引导点 + 页码"的列表，
   其 text_as_html 是无意义的单元格拼接。这里按引导点 + 页码行模式识别，
   把这类 Table 重新归类为 ListItem 并清空 text_as_html。

2. text_as_html 结构推断失败 —— 表现为单元格极少（如修订历史表只识别出 1 个
   单元格）或大量空单元格（双栏/多行表头错乱导致）。这里用空单元格占比给
   metadata 打 `table_structure_quality`（good / partial / poor），下游可据此
   决定是否信赖 text_as_html。

纯后处理，不引入新模型、不改变 hi_res 主链路，仅在 serialize 之后对
ElementData 做修正。
"""
from __future__ import annotations

import re
from typing import Any

from ..models.document import ElementData

# 一行"标题……页码"：结尾是 2 个以上连续点（. 或 …）后跟数字（允许尾随空白）。
_TOC_LINE_RE = re.compile(r"[.…]{2,}\s*\d+\s*$")
# 单元格开标签 <td ...> / <th ...>
_OPEN_CELL_RE = re.compile(r"<(td|th)[ >]")
# 空单元格 <td></td>（含空白）
_EMPTY_CELL_RE = re.compile(r"<td[^>]*>\s*</td>")


def _count_dots(text: str) -> int:
    """统计引导点数量：… 与 ... 之和。"""
    return text.count("\u2026") + text.count("...")


def _is_toc(text: str, dots_threshold: int, line_threshold: int) -> bool:
    """判断一个 Table 的文本是否实为目录。

    特征：整体出现较多引导点，且存在多行"…页码"结尾的行。
    """
    if not text:
        return False
    if _count_dots(text) < dots_threshold:
        return False
    toc_lines = 0
    for line in text.splitlines():
        if line.strip() and _TOC_LINE_RE.search(line):
            toc_lines += 1
            if toc_lines >= line_threshold:
                return True
    return False


def _structure_quality(text_as_html: str | None, empty_ratio_poor: float) -> str:
    """按 text_as_html 的单元格结构给结构质量评级。

    - poor   : text_as_html 缺失/空，或单元格极少（<=1），或空单元格占比过高。
    - partial: 有结构但存在少量空单元格（未到 poor 阈值）。
    - good   : 结构完整，无空单元格。
    """
    if not text_as_html or not text_as_html.strip():
        return "poor"
    cells = len(_OPEN_CELL_RE.findall(text_as_html))
    if cells <= 1:
        return "poor"
    empty = len(_EMPTY_CELL_RE.findall(text_as_html))
    ratio = empty / cells
    if ratio >= empty_ratio_poor:
        return "poor"
    if ratio > 0:
        return "partial"
    return "good"


def postprocess_tables(
    elements: list[ElementData],
    toc_detect: bool = True,
    toc_dots_threshold: int = 3,
    toc_line_threshold: int = 2,
    quality_mark: bool = True,
    empty_cell_ratio_poor: float = 0.4,
) -> tuple[list[ElementData], dict[str, Any]]:
    """对 Table 元素做后处理，返回 (处理后的元素列表, 统计)。

    直接在传入的 ElementData 上原地修正（不删元素），返回同一列表引用。
    """
    table_elements = [e for e in elements if e.category == "Table"]
    reclassified_toc = 0
    quality: dict[str, int] = {"good": 0, "partial": 0, "poor": 0}

    for e in table_elements:
        # 1) 目录/TOC 误判修正
        if toc_detect and _is_toc(e.text, toc_dots_threshold, toc_line_threshold):
            e.category = "ListItem"
            e.metadata = dict(e.metadata)
            e.metadata["is_toc"] = True
            e.metadata["text_as_html"] = None
            e.text_as_html = None
            reclassified_toc += 1
            continue

        # 2) 表格结构质量标记
        if quality_mark:
            q = _structure_quality(e.text_as_html, empty_cell_ratio_poor)
            e.metadata = dict(e.metadata)
            e.metadata["table_structure_quality"] = q
            quality[q] += 1

    stats: dict[str, Any] = {
        "table_elements": len(table_elements),
        "reclassified_toc": reclassified_toc,
        "quality": quality,
    }
    return elements, stats
