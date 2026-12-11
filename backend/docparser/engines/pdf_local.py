"""本地零外部依赖 PDF 解析引擎：版面块分类、同页合并、图片提取与 Markdown 渲染。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from math import isfinite
from typing import Literal

from backend.docparser.config import ParserConfig
from backend.docparser.exceptions import InvalidDocumentError, UnsupportedFormatError
from backend.docparser.models import ParsedBlock, ParsedDocument, ParsedImage, SourceSpan
from backend.docparser.validator import ValidatedInput

# 标题编号与排除规则
_RE_LEVEL1 = re.compile(r"^第\s*[0-9一二三四五六七八九十百千]+\s*[章篇讲]")
_RE_LEVEL3 = re.compile(r"^\d+\.\d+\.\d+")
_RE_LEVEL2 = re.compile(r"^\d+\.\d+")
_RE_CAPTION = re.compile(r"^[图表]\s*\d")
_RE_TOC_DOTS = re.compile(r"\.{4,}|…{2,}")

# 代码启发式（继承自原 extractor.py）
_RE_CODE_STRONG = (
    re.compile(
        r"\b(void|int|char|float|double|long|short|unsigned|signed)\s+\w+\s*\([^;{}]*\)\s*\{?"
    ),
    re.compile(r"\b(uint8_t|uint16_t|uint32_t|int8_t|int16_t|int32_t|size_t|bool)\b"),
    re.compile(r"\b(static|const|volatile|struct|typedef|enum)\b"),
    re.compile(r"\blv_[a-z_0-9]+\s*\("),
    re.compile(r"\bHAL_[A-Z_0-9]+\s*\("),
    re.compile(r"->"),
    re.compile(r"\bfor\s*\(|\bwhile\s*\("),
)
_HAN = re.compile(r"[\u4e00-\u9fff]")
_MONO_FONT = re.compile(r"mono|courier|consol|menlo|fira.?code|source.?code", re.IGNORECASE)
_CODE_MERGE_GAP = 30.0
_ALLOWED_IMG_EXTS = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
}


@dataclass(frozen=True)
class _RawBlock:
    page: int
    bbox: tuple[float, float, float, float] | None
    block_type: Literal["text", "title", "code", "image"]
    text: str
    heading_level: int | None = None


def heading_level(text: str) -> int | None:
    """推断标题层级 1/2/3；排除图表题与目录点线行。"""
    t = (text or "").strip()
    if not t or len(t) > 120 or "\n" in t:
        return None
    if _RE_CAPTION.match(t) or _RE_TOC_DOTS.search(t):
        return None
    if _RE_LEVEL1.match(t):
        return 1
    if _RE_LEVEL3.match(t):
        return 3
    if _RE_LEVEL2.match(t):
        return 2
    return None


def looks_like_code(text: str) -> bool:
    """启发式判断文本块是否为 C 代码段。"""
    t = (text or "").strip()
    if not t:
        return False
    if re.search(
        r"^[ \t]*#\s*(include|define|if|ifdef|ifndef|endif|pragma|elif|else)\b", t, re.MULTILINE
    ):
        return True
    hits = sum(1 for p in _RE_CODE_STRONG if p.search(t))
    if hits >= 2 or (hits >= 1 and "{" in t and "}" in t):
        return True
    if hits >= 1 and t.rstrip().endswith(";") and not _HAN.search(t):
        return True
    lines = [ln for ln in t.splitlines() if ln.strip()]
    if hits >= 1 and len(lines) >= 2:
        return sum(1 for ln in lines if ln.rstrip().endswith(";")) >= 2
    return False


def _merge_adjacent_code(blocks: list[_RawBlock]) -> list[_RawBlock]:
    merged: list[_RawBlock] = []
    for b in blocks:
        prev = merged[-1] if merged else None
        if (
            prev is not None
            and prev.block_type == "code"
            and b.block_type == "code"
            and prev.page == b.page
            and prev.bbox is not None
            and b.bbox is not None
            and b.bbox[1] - prev.bbox[3] <= _CODE_MERGE_GAP
        ):
            merged[-1] = _RawBlock(
                page=b.page,
                bbox=(
                    min(prev.bbox[0], b.bbox[0]),
                    prev.bbox[1],
                    max(prev.bbox[2], b.bbox[2]),
                    b.bbox[3],
                ),
                block_type="code",
                text=prev.text + "\n" + b.text,
            )
        else:
            merged.append(b)
    return merged


def _group_text_blocks(blocks: list[_RawBlock], *, max_chars: int) -> list[_RawBlock]:
    """同页窄列垂直相邻文本块几何聚合（吸收自原 layout_grouping.py）。"""
    result: list[_RawBlock] = []
    prev: _RawBlock | None = None
    corridor: tuple[float, float] | None = None
    first_left = 0.0

    for blk in blocks:
        bbox = blk.bbox
        eligible = (
            blk.block_type == "text"
            and bool(blk.text.strip())
            and bbox is not None
            and all(isfinite(v) for v in bbox)
            and bbox[0] < bbox[2]
            and bbox[1] < bbox[3]
        )
        if not eligible:
            result.append(blk)
            prev = None
            corridor = None
            continue
        assert bbox is not None
        if prev is not None and corridor is not None and prev.bbox is not None:
            cur = result[-1]
            gap = bbox[1] - prev.bbox[3]
            overlap = min(corridor[1], bbox[2]) - max(corridor[0], bbox[0])
            narrower = min(corridor[1] - corridor[0], bbox[2] - bbox[0])
            if (
                blk.page == cur.page
                and 0 <= gap <= 12.0
                and overlap >= 0.8 * narrower
                and abs(bbox[0] - first_left) <= 24.0
                and len(cur.text) + 1 + len(blk.text) <= max_chars
                and cur.bbox is not None
            ):
                result[-1] = replace(
                    cur,
                    text=cur.text + "\n" + blk.text,
                    bbox=(
                        min(cur.bbox[0], bbox[0]),
                        min(cur.bbox[1], bbox[1]),
                        max(cur.bbox[2], bbox[2]),
                        max(cur.bbox[3], bbox[3]),
                    ),
                )
                corridor = (max(corridor[0], bbox[0]), min(corridor[1], bbox[2]))
                prev = blk
                continue
        result.append(blk)
        prev = blk
        corridor = (bbox[0], bbox[2])
        first_left = bbox[0]
    return result


class PdfLocalEngine:
    """基于 PyMuPDF 的本地结构化 PDF 解析引擎。"""

    def parse(self, item: ValidatedInput, config: ParserConfig) -> ParsedDocument:
        import pymupdf

        try:
            doc = pymupdf.open(stream=item.content, filetype="pdf")
        except Exception as exc:
            raise InvalidDocumentError("PDF 文件损坏或无法打开") from exc

        raw_blocks: list[_RawBlock] = []
        images: list[ParsedImage] = []
        page_image_refs: dict[int, list[str]] = {}
        seen_xrefs: set[int] = set()

        try:
            flags = pymupdf.TEXT_PRESERVE_WHITESPACE | pymupdf.TEXT_PRESERVE_IMAGES
            for page_idx in range(len(doc)):
                page_num = page_idx + 1
                page = doc[page_idx]
                raw = page.get_text("dict", flags=flags)
                if isinstance(raw, dict):
                    for blk in raw.get("blocks", []):
                        rb = blk.get("bbox", (0, 0, 0, 0))
                        bbox = (float(rb[0]), float(rb[1]), float(rb[2]), float(rb[3]))
                        if blk.get("type") == 1:
                            continue  # 图片统一用 get_images 精确提取
                        lines = blk.get("lines", [])
                        line_spans = [sp for ln in lines for sp in ln.get("spans", [])]
                        if not line_spans:
                            continue
                        text = "\n".join(
                            "".join(sp.get("text", "") for sp in ln.get("spans", []))
                            for ln in lines
                        )
                        if not text.strip():
                            continue
                        fonts = {str(sp.get("font", "")) for sp in line_spans}
                        lvl = heading_level(text)
                        if lvl is not None:
                            raw_blocks.append(_RawBlock(page_num, bbox, "title", text.strip(), lvl))
                        elif any(_MONO_FONT.search(f) for f in fonts) or looks_like_code(text):
                            raw_blocks.append(_RawBlock(page_num, bbox, "code", text))
                        else:
                            raw_blocks.append(_RawBlock(page_num, bbox, "text", text.strip()))

                if config.extract_pdf_images:
                    for img_idx, img_info in enumerate(page.get_images(full=True), start=1):
                        xref = int(img_info[0])
                        if xref in seen_xrefs:
                            continue
                        seen_xrefs.add(xref)
                        extracted = doc.extract_image(xref)
                        if not isinstance(extracted, dict):
                            continue
                        ext = str(extracted.get("ext", "")).lower()
                        img_bytes = extracted.get("image")
                        if ext not in _ALLOWED_IMG_EXTS or not isinstance(
                            img_bytes, (bytes, bytearray)
                        ):
                            continue
                        norm_ext = "jpg" if ext == "jpeg" else ext
                        fname = f"p{page_num}_img{img_idx}.{norm_ext}"
                        ref = f"local://{fname}"
                        images.append(
                            ParsedImage(
                                filename=fname,
                                original_ref=ref,
                                mime_type=_ALLOWED_IMG_EXTS[ext],
                                storage_key="",
                                data=bytes(img_bytes),
                            )
                        )
                        page_image_refs.setdefault(page_num, []).append(ref)
        finally:
            doc.close()

        merged = _merge_adjacent_code(raw_blocks)
        if config.layout_grouping_enabled:
            merged = _group_text_blocks(merged, max_chars=config.layout_max_chars)

        # 按阅读顺序渲染 Markdown 并记录精确字符区间与 SourceSpan
        parts: list[str] = []
        parsed_blocks: list[ParsedBlock] = []
        spans: list[SourceSpan] = []
        cursor = 0
        last_page_emitted_imgs: set[int] = set()

        def _emit(
            btype: Literal["text", "title", "code", "image"],
            rendered: str,
            page_no: int,
            bbox: tuple[float, float, float, float] | None,
            lvl: int | None = None,
        ) -> None:
            nonlocal cursor
            if parts:
                parts.append("\n\n")
                cursor += 2
            start = cursor
            parts.append(rendered)
            cursor += len(rendered)
            loc = json.dumps(
                {
                    "type": "pdf",
                    "page": page_no,
                    **({"bbox": list(bbox)} if bbox is not None else {}),
                    "block_type": btype,
                }
            )
            spans.append(SourceSpan(start=start, end=cursor, locator_json=loc))
            parsed_blocks.append(
                ParsedBlock(
                    block_type=btype,
                    content=rendered,
                    page=page_no,
                    bbox=bbox,
                    heading_level=lvl,
                    start=start,
                    end=cursor,
                )
            )

        for blk in merged:
            if blk.block_type == "title" and blk.heading_level:
                rendered = f"{'#' * blk.heading_level} {blk.text}"
            elif blk.block_type == "code":
                rendered = f"```\n{blk.text.rstrip()}\n```"
            else:
                rendered = blk.text
            _emit(blk.block_type, rendered, blk.page, blk.bbox, blk.heading_level)

        # 补充纯图页（无文本块但有图片的页面）引用，防止扫描页图片丢失
        for page_no, refs in sorted(page_image_refs.items()):
            if page_no in last_page_emitted_imgs:
                continue
            last_page_emitted_imgs.add(page_no)
            for ref in refs:
                _emit("image", f"![page_{page_no}]({ref})", page_no, None)

        markdown = "".join(parts)
        if not markdown.strip() and not images:
            raise UnsupportedFormatError("PDF 未提取到可用文本或图片（可能是空白或加密扫描件）")

        return ParsedDocument(
            markdown=markdown,
            metadata={"engine": "local-pymupdf"},
            sources=tuple(spans),
            images=tuple(images),
            blocks=tuple(parsed_blocks),
            source_sha256=item.sha256,
        )
