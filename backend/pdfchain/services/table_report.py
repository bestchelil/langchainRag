# -*- coding: utf-8 -*-
"""把解析出的表格单独导出为 Markdown，便于人工检查表格文本与 HTML。"""
from __future__ import annotations

from pathlib import Path

from ..models.document import ElementData


def save_tables_report(
    elements: list[ElementData],
    output_path: str | Path,
    pdf_name: str = "",
) -> str | Path:
    """导出所有 Table 元素到 Markdown 文件（文本 + text_as_html）。

    跨页合并后的续表（metadata.is_continuation=True）不单独列出，
    其数据已并入前页表格；被合并的前页表格按「第 X-Y 页」标注。
    """
    tables = [e for e in elements if e.category == "Table"]
    logical_tables = [e for e in tables if not (e.metadata or {}).get("is_continuation")]
    continuations = [e for e in tables if (e.metadata or {}).get("is_continuation")]
    lines: list[str] = []
    lines.append("# 表格解析清单")
    lines.append("")
    if pdf_name:
        lines.append(f"文档：{pdf_name}")
        lines.append("")
    lines.append(f"共 {len(logical_tables)} 个表格")
    if continuations:
        lines.append(f"（另有 {len(continuations)} 个跨页续表已合并进前页表格，不再单列）")
    lines.append("")

    for i, e in enumerate(logical_tables, 1):
        engine = (e.metadata or {}).get("ocr_engine", "tesseract")
        md = e.metadata or {}
        if md.get("cross_page"):
            page_label = f"第 {e.page_number}-{md.get('page_end')} 页（跨页合并）"
        else:
            page_label = f"第 {e.page_number} 页"
        lines.append(f"## 表格 {i} — {page_label}")
        lines.append("")
        lines.append(f"- 元素 ID：`{e.element_id}`")
        lines.append(f"- OCR 引擎：{engine}")
        if md.get("cross_page"):
            lines.append(f"- 跨页：合并自 {', '.join(md.get('merged_from', []))}")
        if md.get("table_structure_quality"):
            lines.append(f"- 结构质量：{md['table_structure_quality']}")
        lines.append("")
        lines.append("**文本：**")
        lines.append("")
        lines.append("```text")
        lines.append(e.text or "（空）")
        lines.append("```")
        lines.append("")
        lines.append("**表格 HTML：**")
        lines.append("")
        if e.text_as_html:
            lines.append(e.text_as_html)
        else:
            lines.append("（无 text_as_html）")
        lines.append("")

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines), encoding="utf-8")
    return out
