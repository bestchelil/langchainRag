# -*- coding: utf-8 -*-
"""表格区域用 RapidOCR(PP-OCRv3) 重识别，纠正 tesseract 的中文错字。

unstructured hi_res 内部用 tesseract 做 OCR，对中文（尤其表格内小字）错字较多
（如「说明」->「讹 页」、「ATK-MWS3S」->「ATIK-MWS3S」）。这里保留 hi_res 的版面与
元素检测结果，只对每个 Table 元素裁剪其坐标区域、用 RapidOCR 重新识别：

- 替换 `text` 字段（扁平文本）。
- 若 `correct_html=True`，同时用 RapidTable(SLANet, ppstructure_zh) 重建表格结构，
  并把 RapidOCR 的识别结果按单元格框映射回 `text_as_html`（纠正结构里的单元格文字）。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ..models.document import ElementData
from ..utils.logger import get_logger

log = get_logger(__name__)


def _get_rapidocr() -> Any:
    from rapidocr_onnxruntime import RapidOCR

    return RapidOCR()


def _get_rapidtable() -> Any:
    from rapid_table import ModelType, RapidTable, RapidTableInput

    return RapidTable(RapidTableInput(model_type=ModelType.PPSTRUCTURE_ZH, use_ocr=True))


def correct_table_text(
    elements: list[ElementData],
    pdf_path: str | Path,
    ocr_engine: Any = None,
    table_engine: Any = None,
    correct_html: bool = False,
    dpi: int = 300,
    padding: float = 0.01,
) -> tuple[list[ElementData], dict[str, int]]:
    """对每个 Table 元素裁剪区域并重 OCR，替换 text；可选重建 text_as_html。

    padding: 相对表格宽高的外扩比例（避免切掉边缘文字）。
    返回 (elements, stats)，stats 含 tables / corrected / skipped / html_corrected。
    """
    import cv2
    import numpy as np
    import pymupdf

    if ocr_engine is None:
        ocr_engine = _get_rapidocr()
    if table_engine is None and correct_html:
        table_engine = _get_rapidtable()

    # 按页分组，避免同一页重复渲染
    tables_by_page: dict[int, list[ElementData]] = {}
    stats = {"tables": 0, "corrected": 0, "skipped": 0, "html_corrected": 0}
    for e in elements:
        if e.category != "Table":
            continue
        stats["tables"] += 1
        if not (e.coordinates and e.coordinates.get("points") and e.page_number is not None):
            stats["skipped"] += 1
            continue
        tables_by_page.setdefault(e.page_number, []).append(e)

    if not tables_by_page:
        return elements, stats

    with pymupdf.open(str(pdf_path)) as doc:
        for page_no, tables in tables_by_page.items():
            if page_no < 1 or page_no > doc.page_count:
                stats["skipped"] += len(tables)
                continue
            page = doc[page_no - 1]
            pix = page.get_pixmap(dpi=dpi)
            img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(
                pix.height, pix.width, pix.n
            )
            # pymupdf 输出 RGB，与 RapidOCR 文件路径加载（PIL->RGB）一致
            if img.shape[2] == 4:
                img = img[:, :, :3]

            for e in tables:
                coords = e.coordinates
                layout_w = float(coords.get("layout_width") or 1)
                layout_h = float(coords.get("layout_height") or 1)
                points = coords.get("points") or []
                if not points:
                    stats["skipped"] += 1
                    continue

                xs = [float(p[0]) for p in points]
                ys = [float(p[1]) for p in points]
                min_x, max_x = min(xs), max(xs)
                min_y, max_y = min(ys), max(ys)

                scale_x = pix.width / layout_w
                scale_y = pix.height / layout_h
                pad_x = (max_x - min_x) * padding
                pad_y = (max_y - min_y) * padding

                x0 = max(0, int((min_x - pad_x) * scale_x))
                x1 = min(pix.width, int((max_x + pad_x) * scale_x))
                y0 = max(0, int((min_y - pad_y) * scale_y))
                y1 = min(pix.height, int((max_y + pad_y) * scale_y))

                if x1 <= x0 or y1 <= y0:
                    stats["skipped"] += 1
                    continue

                crop = img[y0:y1, x0:x1]
                result, _ = ocr_engine(crop)
                if not result:
                    stats["skipped"] += 1
                    continue

                lines = [str(item[1]) for item in result]
                e.text = "\n".join(lines)
                e.metadata["ocr_engine"] = "rapidocr_ppocrv3"
                e.metadata["ocr_corrected"] = True
                stats["corrected"] += 1

                if table_engine is not None:
                    try:
                        # RapidOCR 返回 [[box.tolist(), text, score_str], ...]
                        boxes = np.array([item[0] for item in result], dtype=np.float32)
                        texts = tuple(str(item[1]) for item in result)
                        scores = tuple(float(item[2]) for item in result)
                        # RapidTable LoadImage 对文件路径做 RGB->BGR，模型按 BGR 训练
                        crop_bgr = cv2.cvtColor(crop, cv2.COLOR_RGB2BGR)
                        tres = table_engine(crop_bgr, ocr_results=[(boxes, texts, scores)])
                        if tres.pred_htmls:
                            html = tres.pred_htmls[0]
                            e.text_as_html = html
                            e.metadata["text_as_html"] = html
                            e.metadata["table_html_engine"] = "rapidtable_slanet_zh"
                            e.metadata["table_html_corrected"] = True
                            stats["html_corrected"] += 1
                    except Exception as ex:  # noqa: BLE001
                        log.warning(
                            "表格 HTML 重建失败 (p%d %s): %s", page_no, e.element_id, ex
                        )

    return elements, stats
