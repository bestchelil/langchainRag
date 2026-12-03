# -*- coding: utf-8 -*-
"""testdemo01 PDF 解析链路的自包含子包（移植到 langchainRag）。

对外暴露单一入口 ``parse_document``，以及构成链路的各 service 函数与数据模型，
供 langchainRag 内部复用。全部解析参数由 ``backend.pdfchain.config`` 统一控制。

典型调用：

    from backend.pdfchain import parse_document
    doc = parse_document("D:/path/to/some.pdf")
    print(doc.element_count, doc.elements)

依赖边界：
- 纯 Python 后处理（serialize / header_footer_filter / image_dedup /
  table_postprocess / table_merge / table_continuation / table_report）无需重型依赖。
- parse_pdf（unstructured hi_res）与 correct_table_text（RapidOCR）按需惰性 import，
  缺失依赖时会在对应步骤抛 ModuleNotFoundError（不影响导入本包）。
"""
from __future__ import annotations

from .config import configure_environment
from .facade import parse_document
from .models.document import DocumentData, ElementData
from .parser.pdf_parser import parse_pdf, validate_pdf
from .services.header_footer_filter import filter_header_footer, save_noise_report
from .services.image_dedup import deduplicate_images
from .services.serialization import serialize_element
from .services.table_continuation import fix_continuation_rows
from .services.table_merge import merge_cross_page_tables
from .services.table_ocr import correct_table_text
from .services.table_postprocess import postprocess_tables
from .services.table_report import save_tables_report

__all__ = [
    "parse_document",
    "configure_environment",
    "parse_pdf",
    "validate_pdf",
    "serialize_element",
    "filter_header_footer",
    "save_noise_report",
    "deduplicate_images",
    "postprocess_tables",
    "correct_table_text",
    "merge_cross_page_tables",
    "fix_continuation_rows",
    "save_tables_report",
    "DocumentData",
    "ElementData",
]
