"""pdfchain 适配层：把 backend/pdfchain 的解析结果接入现有版面块切分链路。

这是 docs/12「A 档 = PyMuPDF 轻量自研」之外的一条可选重解析链（unstructured hi_res：
OCR + 版面模型 + 表格结构 + 图片提取 + 大量后处理）。接入原则：

- 只动「解析 → 切分」两层，复用 extractor.Block / chunker.chunk_blocks 契约与
  DocumentChunk 落库；检索、问答、vector_store 零改动。
- 重型依赖（unstructured / RapidOCR / opencv）全部惰性 import，缺依赖时抛
  ImportError，由 processor 回退到现有 PyMuPDF 路径。
- 优先读预解析 JSON（backend/data/parsed/<stem>.json），避免每次入库都跑一遍
  hi_res 解析；JSON 比源 PDF 旧时自动重新解析。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from backend.app.services.extractor import Block, heading_level, looks_like_code

# 类别 → block_type（v1 默认决策）。
# - text：进入 split_recursive 做父/子两级切分（正文、列表、图注、页眉页脚残留等）。
# - title：父块边界（作 heading 前缀，不单独成块）。
# - table / code / image：原子块，不在块内做递归切分。
_CATEGORY_TO_BLOCK_TYPE: dict[str, str] = {
    "Title": "title",
    "NarrativeText": "text",
    "UncategorizedText": "text",
    "ListItem": "text",
    "FigureCaption": "text",
    "Header": "text",
    "Footer": "text",
    "Formula": "text",
    "Table": "table",
    "Code": "code",
    "CodeBlock": "code",
    "Image": "image",
    "PageBreak": "text",
    "PageNumber": "text",
}

# 标题层级阈值：编号层级 <= 该值视为父块边界（「二级标题做父块」）；
# 更深层标题（三级 X.Y.Z）当正文处理。
# 注意：unstructured 的 category_depth 实测全为 None（LVGL 手册 21+7 个 Title 无一有层级），
# 因此改用编号正则推断层级。
_HEADING_MAX_DEPTH = 2

def _points_to_bbox(
    coordinates: dict[str, Any] | None,
) -> tuple[float, float, float, float] | None:
    """把 unstructured coordinates 的 points 列表转成轴对齐 bbox (x0, y0, x1, y1)。"""
    if not coordinates:
        return None
    points = coordinates.get("points")
    if not points:
        return None
    try:
        xs = [float(p[0]) for p in points]
        ys = [float(p[1]) for p in points]
    except (TypeError, IndexError, ValueError):
        return None
    return (min(xs), min(ys), max(xs), max(ys))


def load_document_data(pdf_path: Path, json_dir: str = "") -> Any:
    """读取预解析 JSON（DocumentData）；不存在/过期/损坏时惰性 import pdfchain 现场解析。

    json_dir 为空时默认 backend/data/parsed。返回 backend.pdfchain DocumentData。
    缺 unstructured 环境时抛 ImportError（调用方 processor 应回退 PyMuPDF 路径）。
    """
    from backend.app.config import BACKEND_ROOT
    from backend.pdfchain.models.document import DocumentData

    base = Path(json_dir) if json_dir else (BACKEND_ROOT / "data" / "parsed")
    json_path = base / f"{pdf_path.stem}.json"
    if json_path.exists():
        try:
            data = DocumentData.model_validate(json.loads(json_path.read_text(encoding="utf-8")))
            # 预解析结果比源 PDF 旧（源文件更新过）则重新解析，避免切到过期内容。
            if json_path.stat().st_mtime >= pdf_path.stat().st_mtime:
                return data
        except Exception:
            pass  # JSON 损坏/结构不符则重新解析

    from backend.pdfchain.facade import parse_document  # 惰性：unstructured 重依赖

    return parse_document(str(pdf_path), output_dir=str(base), save_json=True)


def elements_to_blocks(elements: list[Any]) -> list[Block]:
    """把 ElementData 列表转成 Block 列表（标题边界 + heading 前缀 + 类别映射 + 坐标转换）。

    - Title（category_depth <= _HEADING_MAX_DEPTH）→ 父块边界，其文本作为下一段正文的
      heading 前缀（让父块内容带上所属章节标题）。
    - Table / Code / Image → 原子块（block_type 对应 table/code/image，anchor_id=element_id）。
    - 其余文本类别 → 按标题边界聚合成 text 块，交给 chunk_blocks 递归切分。
    """
    blocks: list[Block] = []
    buf: list[str] = []
    buf_page: int | None = None
    buf_bbox: tuple[float, float, float, float] | None = None
    heading = ""

    def flush() -> None:
        nonlocal buf, buf_page, buf_bbox
        if not buf:
            return
        content = "\n".join(buf)
        if heading:
            content = f"{heading}\n{content}"
        blocks.append(Block(page=buf_page, bbox=buf_bbox, block_type="text", text=content))
        buf = []
        buf_page = None
        buf_bbox = None

    for el in elements:
        category = getattr(el, "category", "") or ""
        btype = _CATEGORY_TO_BLOCK_TYPE.get(category, "text")
        page = getattr(el, "page_number", None)
        bbox = _points_to_bbox(getattr(el, "coordinates", None))

        if btype == "title":
            level = heading_level(getattr(el, "text", "") or "")
            if level is not None and level <= _HEADING_MAX_DEPTH:
                flush()
                heading = (getattr(el, "text", "") or "").strip()
            else:
                # 伪标题（图表题）或深层级标题（X.Y.Z）→ 当正文
                text = (getattr(el, "text", "") or "").strip()
                if text:
                    if buf_page is None:
                        buf_page, buf_bbox = page, bbox
                    buf.append(text)
            continue

        if btype in ("table", "code", "image"):
            flush()
            text = (getattr(el, "text", "") or "")
            if btype == "image":
                text = ""  # 图片无 OCR，占位文本不作为内容；caption 已作为正文进入 text 块
            blocks.append(
                Block(
                    page=page,
                    bbox=bbox,
                    block_type=btype,
                    text=text,
                    anchor_id=getattr(el, "element_id", None),
                )
            )
            continue

        # 文本类（NarrativeText / ListItem / FigureCaption / Header / Footer / Formula ...）
        text = (getattr(el, "text", "") or "").strip()
        if not text:
            continue
        if looks_like_code(text):
            # unstructured 把 C 代码识别成 NarrativeText/UncategorizedText，这里重归类为 code 原子块。
            flush()
            blocks.append(
                Block(
                    page=page,
                    bbox=bbox,
                    block_type="code",
                    text=text,
                    anchor_id=getattr(el, "element_id", None),
                )
            )
            continue
        if buf_page is None:
            buf_page, buf_bbox = page, bbox
        buf.append(text)

    flush()
    return blocks
