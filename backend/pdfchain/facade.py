# -*- coding: utf-8 -*-
"""PDF 解析链路的单一调用入口（facade）。

把 testdemo01/main.py 的编排逻辑抽成可复用函数，供 langchainRag 内部直接调用：

    from backend.pdfchain import parse_document
    doc = parse_document("D:/path/to/some.pdf")

    # 或指定输出目录
    doc = parse_document("some.pdf", output_dir="D:/path/to/out")

依赖说明（关键边界）：
- 数据模型 + 纯 Python 后处理（serialize / header_footer_filter / image_dedup /
  table_postprocess / table_merge / table_continuation / table_report）可直接在
  langchainRag 环境运行。
- parse_pdf（unstructured hi_res）+ correct_table_text（RapidOCR）依赖重型库：
  unstructured / unstructured-inference / rapidocr_onnxruntime / rapid_table / opencv 等。
  这些库缺失时，对应步骤会抛出 ModuleNotFoundError 并给出提示（惰性 import）。
"""
from __future__ import annotations

import json
import time
import traceback
from collections import Counter
from pathlib import Path
from typing import Any
from uuid import uuid4

from .config import (
    HEADER_FOOTER_BOTTOM_RATIO,
    HEADER_FOOTER_CONSECUTIVE_PAGES,
    HEADER_FOOTER_FILTER,
    HEADER_FOOTER_MIN_REPEAT_PAGES,
    HEADER_FOOTER_REPEAT_RATIO,
    HEADER_FOOTER_REPORT,
    HEADER_FOOTER_STRIP_CATEGORY,
    HEADER_FOOTER_TOP_RATIO,
    IMAGE_DEDUP,
    IMAGE_DIR,
    IMAGE_FILTER_REPEATING,
    IMAGE_REPEATING_PAGE_RATIO,
    PARSED_DIR,
    TABLE_CONTINUATION,
    TABLE_EMPTY_CELL_RATIO_POOR,
    TABLE_HTML_CORRECT,
    TABLE_MERGE,
    TABLE_MERGE_HEADER_ZONE_RATIO,
    TABLE_MERGE_MIN_HEADER_PAGES,
    TABLE_MERGE_NEAR_BOTTOM_RATIO,
    TABLE_OCR,
    TABLE_OCR_DPI,
    TABLE_OCR_PADDING,
    TABLE_POSTPROCESS,
    TABLE_QUALITY_MARK,
    TABLE_REPORT,
    TABLE_TOC_DETECT,
    TABLE_TOC_DOTS_THRESHOLD,
    TABLE_TOC_LINE_THRESHOLD,
    configure_environment,
)
from .models.document import DocumentData
from .parser.pdf_parser import parse_pdf, validate_pdf
from .services.header_footer_filter import filter_header_footer, save_noise_report
from .services.image_dedup import deduplicate_images
from .services.serialization import serialize_element
from .services.table_continuation import fix_continuation_rows
from .services.table_merge import merge_cross_page_tables
from .services.table_ocr import correct_table_text
from .services.table_postprocess import postprocess_tables
from .services.table_report import save_tables_report
from .utils.logger import get_logger


def read_page_count(pdf_path: Path) -> int | None:
    """读取真实 PDF 页数：优先 pymupdf，回退 pypdf，再失败返回 None。"""
    try:
        import pymupdf

        with pymupdf.open(str(pdf_path)) as doc:
            return int(doc.page_count)
    except Exception:
        pass
    try:
        from pypdf import PdfReader

        return len(PdfReader(str(pdf_path)).pages)
    except Exception:
        return None


def format_statistics(
    pdf_name: str,
    page_count: int | None,
    elements: list,
    extra_lines: list[str] | None = None,
) -> str:
    cats = Counter(str(getattr(e, "category", None)) for e in elements)
    lines = [
        "========== PDF 解析统计 ==========",
        "",
        f"文档名称：{pdf_name}",
        f"页面数量：{page_count if page_count is not None else '未知'}",
        f"元素总数：{len(elements)}",
        "",
        "元素类型统计：",
        "",
    ]
    for cat, n in cats.most_common():
        lines.append(f"{cat:<20} {n}")
    if extra_lines:
        lines += [""] + list(extra_lines)
    lines += ["", "=================================="]
    return "\n".join(lines)


def parse_document(
    pdf_path: str | Path,
    output_dir: str | Path | None = None,
    strategy: str | None = None,
    *,
    save_json: bool = True,
    export_tables_report: bool | None = None,
    export_noise_report: bool | None = None,
    log: Any = None,
) -> DocumentData:
    """对单个 PDF 跑完整解析链路，返回 DocumentData（可选落盘 JSON / 报告）。

    与 testdemo01/main.py 的 main() 编排等价，差异仅在：
    - 显式传入 pdf_path（不依赖 INPUT_DIR 搜索）；
    - output_dir 缺省取 config.PARSED_DIR，可覆盖；
    - 报告/JSON 落盘可单独关闭，便于嵌入 langchainRag 的文档处理流程。

    Parameters:
        pdf_path: 输入 PDF 路径。
        output_dir: 结果 JSON 与 Markdown 报告的输出目录（None 用 config.PARSED_DIR）。
        strategy: 覆盖解析策略 fast / hi_res / ocr_only（None 用 config.PDF_STRATEGY）。
        save_json: 是否写 <stem>.json。
        export_tables_report / export_noise_report: 是否写对应 Markdown（None 用 config 开关）。

    Returns:
        DocumentData（document_id / file_name / file_path / file_size / page_count /
        element_count / elements）。
    """
    configure_environment()
    log = log or get_logger("pdf_parser")
    t0 = time.time()

    pdf_path = Path(pdf_path)
    validate_pdf(pdf_path)
    out_dir = Path(output_dir) if output_dir else PARSED_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    image_dir = IMAGE_DIR / pdf_path.stem

    log.info("开始解析 PDF: %s", pdf_path)
    log.info("文件大小: %d 字节", pdf_path.stat().st_size)

    try:
        elements = parse_pdf(pdf_path, image_dir, strategy=strategy)
    except Exception:
        log.error("解析失败:\n%s", traceback.format_exc())
        raise

    parse_seconds = time.time() - t0
    log.info("解析完成，元素数量: %d，耗时 %.1fs", len(elements), parse_seconds)

    if not elements:
        log.warning(
            "解析结果为 0 个元素，可能为解析失败而非真正空文档。"
            "fast 策略需先安装 spaCy 模型 en_core_web_sm（首次运行会自动下载）；"
            "hi_res 策略需 OCR 环境可用。请检查环境后重试。"
        )

    page_count = read_page_count(pdf_path)
    elements_data = [serialize_element(i, e) for i, e in enumerate(elements)]

    # 页眉/页脚去噪
    noise_stats: dict = {}
    if HEADER_FOOTER_FILTER:
        elements_data, noise_stats = filter_header_footer(
            elements_data,
            page_count,
            enabled=HEADER_FOOTER_FILTER,
            top_ratio=HEADER_FOOTER_TOP_RATIO,
            bottom_ratio=HEADER_FOOTER_BOTTOM_RATIO,
            repeat_ratio=HEADER_FOOTER_REPEAT_RATIO,
            min_repeat_pages=HEADER_FOOTER_MIN_REPEAT_PAGES,
            consecutive_min_pages=HEADER_FOOTER_CONSECUTIVE_PAGES,
            strip_category_noise=HEADER_FOOTER_STRIP_CATEGORY,
        )
        log.info(
            "页眉/页脚去噪: 删除 %d 个元素（重复页数门槛 %s），明细 %s",
            noise_stats["removed"],
            noise_stats.get("repeat_threshold"),
            noise_stats["removed_by_rule"],
        )
        if noise_stats["removed_files"]:
            log.info("页眉/页脚去噪: 删除图片文件 %d 个", noise_stats["removed_files"])
        if (export_noise_report if export_noise_report is not None else HEADER_FOOTER_REPORT) and noise_stats["records"]:
            report_path = save_noise_report(
                noise_stats["records"],
                out_dir / f"{pdf_path.stem}_noise.md",
                pdf_name=pdf_path.name,
                stats=noise_stats,
            )
            log.info("页眉/页脚去噪清单保存至: %s", report_path)

    # 图片后处理
    elements_data, image_stats = deduplicate_images(
        elements_data,
        page_count,
        dedup=IMAGE_DEDUP,
        filter_repeating=IMAGE_FILTER_REPEATING,
        repeating_page_ratio=IMAGE_REPEATING_PAGE_RATIO,
    )
    if image_stats["removed_repeating_elements"] or image_stats["deduped_elements"]:
        log.info("图片后处理: 原始 %d 张, 移除页眉/页脚 %d 张, 去重 %d 张, 保留 %d 张",
                 image_stats["image_elements"],
                 image_stats["removed_repeating_elements"],
                 image_stats["deduped_elements"],
                 image_stats["kept_image_elements"])

    # 表格后处理：目录误判修正 + 结构质量标记
    if TABLE_POSTPROCESS:
        elements_data, table_stats = postprocess_tables(
            elements_data,
            toc_detect=TABLE_TOC_DETECT,
            toc_dots_threshold=TABLE_TOC_DOTS_THRESHOLD,
            toc_line_threshold=TABLE_TOC_LINE_THRESHOLD,
            quality_mark=TABLE_QUALITY_MARK,
            empty_cell_ratio_poor=TABLE_EMPTY_CELL_RATIO_POOR,
        )
        if table_stats["reclassified_toc"] or any(table_stats["quality"].values()):
            log.info(
                "表格后处理: 表格 %d 个, 目录重归类 %d 个, 结构质量 good/partial/poor = %d/%d/%d",
                table_stats["table_elements"],
                table_stats["reclassified_toc"],
                table_stats["quality"]["good"],
                table_stats["quality"]["partial"],
                table_stats["quality"]["poor"],
            )

    # 表格 OCR 纠正
    if TABLE_OCR:
        elements_data, ocr_stats = correct_table_text(
            elements_data,
            pdf_path,
            dpi=TABLE_OCR_DPI,
            padding=TABLE_OCR_PADDING,
            correct_html=TABLE_HTML_CORRECT,
        )
        log.info(
            "表格 OCR 纠正: 表格 %d 个, 纠正 %d 个, 跳过 %d 个, HTML 重建 %d 个",
            ocr_stats["tables"],
            ocr_stats["corrected"],
            ocr_stats["skipped"],
            ocr_stats.get("html_corrected", 0),
        )

    # 跨页表格合并
    if TABLE_MERGE:
        elements_data, merge_stats = merge_cross_page_tables(
            elements_data,
            enabled=TABLE_MERGE,
            header_zone_ratio=TABLE_MERGE_HEADER_ZONE_RATIO,
            near_bottom_ratio=TABLE_MERGE_NEAR_BOTTOM_RATIO,
            min_header_pages=TABLE_MERGE_MIN_HEADER_PAGES,
        )
        if merge_stats["merged"]:
            log.info(
                "跨页表格合并: 合并 %d 组, 剥离页眉行 %d 处",
                merge_stats["merged"],
                merge_stats["stripped_headers"],
            )

    # 表格续行修复
    if TABLE_CONTINUATION:
        elements_data, cont_stats = fix_continuation_rows(
            elements_data,
            enabled=TABLE_CONTINUATION,
        )
        if cont_stats["merged_stray_rows"] or cont_stats["merged_spec_overflow"]:
            log.info(
                "表格续行修复: 溢出行并回 %d 处, 规格续行并回 %d 处",
                cont_stats["merged_stray_rows"],
                cont_stats["merged_spec_overflow"],
            )

    document = DocumentData(
        document_id=str(uuid4()),
        file_name=pdf_path.name,
        file_path=str(pdf_path),
        file_size=pdf_path.stat().st_size,
        page_count=page_count,
        element_count=len(elements_data),
        elements=elements_data,
    )

    if save_json:
        output_path = out_dir / f"{pdf_path.stem}.json"
        with open(output_path, "w", encoding="utf-8") as f:
            json.dump(document.model_dump(mode="json"), f, ensure_ascii=False, indent=4)
        log.info("解析结果保存至: %s", output_path)

    if export_tables_report if export_tables_report is not None else TABLE_REPORT:
        report_path = save_tables_report(
            elements_data,
            out_dir / f"{pdf_path.stem}_tables.md",
            pdf_name=pdf_path.name,
        )
        log.info("表格清单保存至: %s", report_path)

    stats_text = format_statistics(
        pdf_path.name,
        page_count,
        elements_data,
        extra_lines=[
            f"页眉/页脚去噪：删除 {noise_stats.get('removed', 0)} 个元素"
            f"（{noise_stats.get('removed_by_rule', {})}），"
            f"删除图片文件 {noise_stats.get('removed_files', 0)} 个"
        ]
        if noise_stats
        else None,
    )
    print(stats_text)
    log.info("\n%s", stats_text)

    return document
