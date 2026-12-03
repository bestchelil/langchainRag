# -*- coding: utf-8 -*-
"""PDF 解析链路命令行入口。

用法（在 langchainRag 项目根，使用安装了 unstructured/RapidOCR 的环境）：

    python -m backend.pdfchain.cli D:/path/to/some.pdf
    python -m backend.pdfchain.cli D:/path/to/some.pdf --output-dir D:/out --strategy hi_res

依赖边界同 backend.pdfchain：纯 Python 后处理可直接运行；parse_pdf / correct_table_text
需 unstructured / RapidOCR 环境（缺失时对应步骤抛 ModuleNotFoundError 并提示）。
"""
from __future__ import annotations

import argparse
import sys


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="解析单个 PDF 为统一 JSON（testdemo01 链路）。")
    parser.add_argument("pdf_path", help="输入 PDF 路径")
    parser.add_argument("--output-dir", default=None, help="输出目录（默认 backend/pdfchain config 的 PARSED_DIR）")
    parser.add_argument("--strategy", default=None, choices=["fast", "hi_res", "ocr_only"], help="解析策略（默认 config.PDF_STRATEGY）")
    parser.add_argument("--no-json", action="store_true", help="不写 JSON")
    parser.add_argument("--no-tables-report", action="store_true", help="不写表格清单")
    parser.add_argument("--no-noise-report", action="store_true", help="不写页眉页脚去噪清单")
    args = parser.parse_args(argv)

    from backend.pdfchain import parse_document

    parse_document(
        args.pdf_path,
        output_dir=args.output_dir,
        strategy=args.strategy,
        save_json=not args.no_json,
        export_tables_report=False if args.no_tables_report else None,
        export_noise_report=False if args.no_noise_report else None,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
