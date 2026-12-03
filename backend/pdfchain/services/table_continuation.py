# -*- coding: utf-8 -*-
"""修复 SLANet 对「单元格内多行文本」的行切分误差（续行修复）。

两类问题：
1. 溢出行（stray row）：某行仅「资源」列有内容、其余列全空 —— SLANet 把上一格
   换行的描述拆成了单独一行，需把它并回上一行的说明列（如「（无线模块接）」）。
2. 规格续行（spec overflow）：上一行说明列以 `;` 结尾、本行说明列以「规格:值;」
   打头（如 `FLASH:16MB;PSRAM:8MB;`）—— 这些规格 token 属于上一行内容，需移回上一行。

只改 text_as_html；不删除元素；跳过跨页续表（is_continuation）。
"""
from __future__ import annotations

import re
from typing import Any

from ..models.document import ElementData

_TR_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S | re.I)
_TD_RE = re.compile(r"<td([^>]*)>(.*?)</td>", re.S | re.I)
_TAG_RE = re.compile(r"<[^>]+>")
# 「规格:值;」token，如 FLASH:16MB;  PSRAM:8MB;  ROM:384KB;
_SPEC_TOKENS_RE = re.compile(r"^(?:\s*[A-Za-z0-9][A-Za-z0-9./+-]*\s*:\s*[^;]+;\s*)+")


def _parse_rows(html: str) -> list[str]:
    return _TR_RE.findall(html)


def _parse_cells(row: str) -> list[tuple[str, str]]:
    # [(attrs, inner), ...]
    return _TD_RE.findall(row)


def _cell_plain(inner: str) -> str:
    return _TAG_RE.sub("", inner)


def _rebuild_cell(attrs: str, inner: str) -> str:
    return f"<td{attrs}>{inner}</td>"


def _rebuild_row(cells: list[tuple[str, str]]) -> str:
    return "<tr>" + "".join(_rebuild_cell(a, i) for a, i in cells) + "</tr>"


def _append_inner(inner: str, text: str, sep: str = " ") -> str:
    if not text:
        return inner
    if not inner.strip():
        return text
    return inner.rstrip() + sep + text


def _prev_last_ends_with_semi(prev_cells: list[tuple[str, str]]) -> bool:
    if not prev_cells:
        return False
    return _cell_plain(prev_cells[-1][1]).rstrip().endswith(";")


def fix_continuation_rows(
    elements: list[ElementData],
    enabled: bool = True,
) -> tuple[list[ElementData], dict[str, Any]]:
    if not enabled:
        return elements, {"merged_stray_rows": 0, "merged_spec_overflow": 0}

    merged_stray = 0
    merged_spec = 0

    for e in elements:
        if e.category != "Table":
            continue
        if (e.metadata or {}).get("is_continuation"):
            continue  # 续表内容已合并进前页，跳过
        html = e.text_as_html or ""
        if not html:
            continue
        rows = _parse_rows(html)
        if not rows:
            continue

        new_rows: list[str] = []
        for row in rows:
            cells = _parse_cells(row)
            if not cells:
                new_rows.append(row)
                continue
            texts = [_cell_plain(inner) for _, inner in cells]

            # --- 修复 1：溢出行（stray row） ---
            # 仅首列有内容、其余列全空 → 并回上一行末列，丢弃本行
            if len(cells) >= 2 and texts[0].strip() and not any(t.strip() for t in texts[1:]):
                if new_rows:
                    prev_cells = _parse_cells(new_rows[-1])
                    if prev_cells:
                        stray = texts[0].strip()
                        a, i = prev_cells[-1]
                        prev_cells[-1] = (a, _append_inner(i, stray, sep=""))
                        new_rows[-1] = _rebuild_row(prev_cells)
                        merged_stray += 1
                continue

            # --- 修复 2：规格续行（spec overflow） ---
            if new_rows and texts and texts[-1].strip():
                m = _SPEC_TOKENS_RE.match(texts[-1])
                if m and _prev_last_ends_with_semi(_parse_cells(new_rows[-1])):
                    spec_part = texts[-1][: m.end()].rstrip()
                    remainder = texts[-1][m.end():].lstrip()
                    if spec_part and remainder:
                        prev_cells = _parse_cells(new_rows[-1])
                        pa, pi = prev_cells[-1]
                        prev_cells[-1] = (pa, _append_inner(pi, spec_part, sep=" "))
                        new_rows[-1] = _rebuild_row(prev_cells)
                        ca, ci = cells[-1]
                        cells[-1] = (ca, remainder)
                        merged_spec += 1

            new_rows.append(_rebuild_row(cells))

        e.text_as_html = "<html><body><table>" + "".join(new_rows) + "</table></body></html>"

    return elements, {"merged_stray_rows": merged_stray, "merged_spec_overflow": merged_spec}
