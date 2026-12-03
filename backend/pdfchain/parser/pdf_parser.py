# -*- coding: utf-8 -*-
"""PDF 解析核心：文件校验 + 调用 Unstructured partition_pdf。

复用项目里已验证可用的 hi_res 链路（languages + ocr_mode），并按文档补充
表格结构推断（infer_table_structure）与图片提取（extract_image_block_types）。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..config import (
    EXTRACT_IMAGE_BLOCK_TYPES,
    INFER_TABLE_STRUCTURE,
    OCR_LANGUAGES,
    OCR_MODE,
    PDF_STRATEGY,
)


def partition_pdf(**kwargs: Any) -> list[Any]:
    """Load optional heavy PDF dependencies only for an actual parse request."""
    from unstructured.partition.pdf import partition_pdf as partition

    return partition(**kwargs)


def validate_pdf(pdf_path: Path) -> None:
    """解析前的文件校验，失败时抛出明确异常，而不是让程序直接崩溃。"""
    if not pdf_path.exists():
        raise FileNotFoundError(f"PDF 文件不存在: {pdf_path}")
    if pdf_path.suffix.lower() != ".pdf":
        raise ValueError(f"仅支持 PDF 文件，收到: {pdf_path.suffix!r}")
    if not pdf_path.is_file():
        raise ValueError(f"不是常规文件: {pdf_path}")
    if pdf_path.stat().st_size == 0:
        raise ValueError(f"PDF 文件为空: {pdf_path}")
    # 读取权限检查
    try:
        with pdf_path.open("rb") as f:
            f.read(1)
    except OSError as exc:
        raise PermissionError(f"PDF 文件不可读取: {pdf_path}") from exc


def parse_pdf(
    pdf_path: Path,
    image_dir: Path,
    strategy: str | None = None,
    languages: list[str] | None = None,
    ocr_mode: str | None = None,
) -> list[Any]:
    """校验并解析 PDF，返回 Unstructured Element 集合。

    参数与文档一致；strategy 缺省取 config.PDF_STRATEGY。仅 hi_res/ocr_only
    会携带 OCR 参数，hi_res 额外携带表格结构推断与图片提取参数。
    """
    validate_pdf(pdf_path)
    image_dir.mkdir(parents=True, exist_ok=True)

    strategy = strategy or PDF_STRATEGY
    languages = languages or OCR_LANGUAGES

    kwargs: dict[str, Any] = {}
    if strategy in ("hi_res", "ocr_only"):
        kwargs["ocr_mode"] = ocr_mode or OCR_MODE
    if strategy == "hi_res":
        kwargs["infer_table_structure"] = INFER_TABLE_STRUCTURE
        kwargs["extract_image_block_types"] = EXTRACT_IMAGE_BLOCK_TYPES
        kwargs["extract_image_block_output_dir"] = str(image_dir)

    return partition_pdf(
        filename=str(pdf_path),
        strategy=strategy,
        languages=languages,
        **kwargs,
    )
