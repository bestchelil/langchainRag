"""本地 PDF 解析引擎（参考 WeKnora PDFParser 逐页分类路由 + 流式渲染 + 版面分组）。"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterator
from dataclasses import dataclass, replace
from math import isfinite
from pathlib import Path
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

# 与 WeKnora docreader/parser/pdf_parser.py 对齐的逐页分类阈值
SCAN_IMAGE_AREA_RATIO = 0.5
SCAN_MIN_CHARS_PER_PAGE = 10
LOW_TEXT_IMAGE_RATIO = 0.1
EMBED_REPEAT_PAGE_FRAC = 0.5
EMBED_MAX_IMAGES = 200


@dataclass(frozen=True)
class _RawBlock:
    page: int
    bbox: tuple[float, float, float, float] | None
    block_type: Literal["text", "title", "code", "image"]
    text: str
    heading_level: int | None = None


@dataclass(frozen=True)
class ParsedPdfStream:
    """支持惰性渲染扫描页的流式 PDF 解析载体（供 gRPC ReadStream 使用）。"""

    document: ParsedDocument
    image_count: int
    images: Iterator[ParsedImage]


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


def classify_pdf_page(
    image_area_ratio: float, text_len: int, *, force_scanned: bool = False
) -> str:
    """参照 WeKnora _classify_page：按图片面积占比与字符数判定原生文本页或扫描页。"""
    if force_scanned:
        return "scanned"
    if image_area_ratio >= SCAN_IMAGE_AREA_RATIO:
        return "scanned"
    if text_len < SCAN_MIN_CHARS_PER_PAGE and image_area_ratio >= LOW_TEXT_IMAGE_RATIO:
        return "scanned"
    return "text"


def _page_image_area_ratio(page, raw_dict: dict | None) -> float:
    rect = page.rect
    page_area = float(abs(rect.width) * abs(rect.height))
    if page_area <= 0 or not isinstance(raw_dict, dict):
        return 0.0
    img_area = 0.0
    for blk in raw_dict.get("blocks", []):
        if blk.get("type") == 1:
            rb = blk.get("bbox", (0, 0, 0, 0))
            img_area += abs((float(rb[2]) - float(rb[0])) * (float(rb[3]) - float(rb[1])))
    return img_area / page_area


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


def _render_page_jpeg(page, *, dpi: int, quality: int) -> bytes:
    import pymupdf

    scale = max(72, dpi) / 72.0
    mat = pymupdf.Matrix(scale, scale)
    pixmap = page.get_pixmap(matrix=mat, alpha=False)
    q = min(95, max(1, int(quality)))
    return bytes(pixmap.tobytes("jpeg", jpg_quality=q))


class PdfLocalEngine:
    """基于 PyMuPDF 的本地结构化 PDF 解析引擎，支持 WeKnora 逐页路由与流式渲染。"""

    def _prepare(
        self,
        item: ValidatedInput,
        config: ParserConfig,
        *,
        render_scanned_eagerly: bool,
    ) -> tuple[ParsedDocument, list[tuple[int, str, str]]]:
        import pymupdf

        try:
            doc = pymupdf.open(stream=item.content, filetype="pdf")
        except Exception as exc:
            raise InvalidDocumentError("PDF 文件损坏或无法打开") from exc

        base_name = Path(item.filename or "document").stem or "document"
        raw_blocks: list[_RawBlock] = []
        embedded_images: list[tuple[int, str, ParsedImage]] = []
        scanned_pages: list[tuple[int, str, str]] = []
        seen_xrefs: set[int] = set()
        digest_page_sets: dict[str, set[int]] = {}
        page_classes: dict[int, str] = {}
        text_page_count = 0
        scanned_page_count = 0
        page_count = len(doc)

        try:
            flags = pymupdf.TEXT_PRESERVE_WHITESPACE | pymupdf.TEXT_PRESERVE_IMAGES
            for page_idx in range(page_count):
                page_num = page_idx + 1
                page = doc[page_idx]
                raw = page.get_text("dict", flags=flags)
                raw_dict = raw if isinstance(raw, dict) else {}

                page_text_chars = 0
                page_raw_blocks: list[_RawBlock] = []
                for blk in raw_dict.get("blocks", []):
                    if blk.get("type") == 1:
                        continue
                    rb = blk.get("bbox", (0, 0, 0, 0))
                    bbox = (float(rb[0]), float(rb[1]), float(rb[2]), float(rb[3]))
                    lines = blk.get("lines", [])
                    line_spans = [sp for ln in lines for sp in ln.get("spans", [])]
                    if not line_spans:
                        continue
                    text = "\n".join(
                        "".join(sp.get("text", "") for sp in ln.get("spans", [])) for ln in lines
                    )
                    stripped = text.strip()
                    if not stripped:
                        continue
                    page_text_chars += len(stripped)
                    fonts = {str(sp.get("font", "")) for sp in line_spans}
                    lvl = heading_level(text)
                    if lvl is not None:
                        page_raw_blocks.append(_RawBlock(page_num, bbox, "title", stripped, lvl))
                    elif any(_MONO_FONT.search(f) for f in fonts) or looks_like_code(text):
                        page_raw_blocks.append(_RawBlock(page_num, bbox, "code", text))
                    else:
                        page_raw_blocks.append(_RawBlock(page_num, bbox, "text", stripped))

                ratio = _page_image_area_ratio(page, raw_dict)
                cls = classify_pdf_page(
                    ratio,
                    page_text_chars,
                    force_scanned=bool(getattr(config, "pdf_force_scanned", False)),
                )
                page_classes[page_num] = cls

                if cls == "scanned":
                    scanned_page_count += 1
                    fname = f"{base_name}_page_{page_num}.jpg"
                    ref = f"images/{fname}"
                    scanned_pages.append((page_idx, fname, ref))
                    raw_blocks.append(_RawBlock(page_num, None, "image", f"![{fname}]({ref})"))
                    continue

                text_page_count += 1
                raw_blocks.extend(page_raw_blocks)

                if config.extract_pdf_images and len(embedded_images) < EMBED_MAX_IMAGES:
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
                        raw_img = bytes(img_bytes)
                        if not raw_img:
                            continue
                        digest = hashlib.sha256(raw_img).hexdigest()
                        digest_page_sets.setdefault(digest, set()).add(page_num)
                        norm_ext = "jpg" if ext == "jpeg" else ext
                        fname = f"p{page_num}_img{img_idx}.{norm_ext}"
                        ref = f"local://{fname}"
                        embedded_images.append(
                            (
                                page_num,
                                digest,
                                ParsedImage(
                                    filename=fname,
                                    original_ref=ref,
                                    mime_type=_ALLOWED_IMG_EXTS[ext],
                                    storage_key="",
                                    data=raw_img,
                                ),
                            )
                        )

            # 过滤跨半数以上文本页重复出现的水印/页眉 Logo（页数 >= 3 时启用，对齐 WeKnora）
            repeated_digests: set[str] = set()
            if text_page_count >= 3:
                threshold = max(2, int(text_page_count * EMBED_REPEAT_PAGE_FRAC))
                repeated_digests = {
                    digest
                    for digest, pages in digest_page_sets.items()
                    if len(pages) >= threshold
                }

            kept_images: list[ParsedImage] = []
            page_image_refs: dict[int, list[str]] = {}
            for page_num, digest, parsed_img in embedded_images:
                if digest in repeated_digests:
                    continue
                kept_images.append(parsed_img)
                page_image_refs.setdefault(page_num, []).append(parsed_img.original_ref)

            if render_scanned_eagerly and scanned_pages:
                dpi = int(getattr(config, "pdf_render_dpi", 200))
                quality = int(getattr(config, "pdf_jpeg_quality", 85))
                for page_idx, fname, ref in scanned_pages:
                    jpg_bytes = _render_page_jpeg(doc[page_idx], dpi=dpi, quality=quality)
                    kept_images.append(
                        ParsedImage(
                            filename=fname,
                            original_ref=ref,
                            mime_type="image/jpeg",
                            storage_key="",
                            data=jpg_bytes,
                        )
                    )
        finally:
            doc.close()

        merged = _merge_adjacent_code(raw_blocks)
        if config.layout_grouping_enabled:
            merged = _group_text_blocks(merged, max_chars=config.layout_max_chars)

        parts: list[str] = []
        parsed_blocks: list[ParsedBlock] = []
        spans: list[SourceSpan] = []
        cursor = 0
        emitted_refs: set[str] = set()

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

        # 按页归组保持原生页与扫描页的阅读顺序
        blocks_by_page: dict[int, list[_RawBlock]] = {}
        for blk in merged:
            blocks_by_page.setdefault(blk.page, []).append(blk)

        for page_no in range(1, page_count + 1):
            for blk in blocks_by_page.get(page_no, []):
                if blk.block_type == "title" and blk.heading_level:
                    rendered = f"{'#' * blk.heading_level} {blk.text}"
                elif blk.block_type == "code":
                    rendered = f"```\n{blk.text.rstrip()}\n```"
                else:
                    rendered = blk.text
                _emit(blk.block_type, rendered, blk.page, blk.bbox, blk.heading_level)

            for ref in page_image_refs.get(page_no, []):
                if ref in emitted_refs:
                    continue
                emitted_refs.add(ref)
                _emit("image", f"![page_{page_no}]({ref})", page_no, None)

        markdown = "".join(parts)
        if not markdown.strip() and not kept_images and not scanned_pages:
            raise UnsupportedFormatError("PDF 未提取到可用文本或图片（可能是空白或加密扫描件）")

        image_source_types = {
            **{ref: "scanned_pdf" for _, _, ref in scanned_pages},
            **{
                ref: "pdf_text_layer"
                for refs in page_image_refs.values()
                for ref in refs
            },
        }
        metadata = {
            "engine": "local-pymupdf",
            "page_count": str(page_count),
            "scanned_page_count": str(scanned_page_count),
            "text_page_count": str(text_page_count),
            "image_source_type": "scanned_pdf" if scanned_page_count else "pdf_text_layer",
            "image_source_types": json.dumps(image_source_types, ensure_ascii=False),
        }
        document = ParsedDocument(
            markdown=markdown,
            metadata=metadata,
            sources=tuple(spans),
            images=tuple(kept_images),
            blocks=tuple(parsed_blocks),
            source_sha256=item.sha256,
        )
        return document, scanned_pages

    def parse(self, item: ValidatedInput, config: ParserConfig) -> ParsedDocument:
        document, _ = self._prepare(item, config, render_scanned_eagerly=True)
        return document

    def parse_stream(self, item: ValidatedInput, config: ParserConfig) -> ParsedPdfStream:
        """为 gRPC ReadStream 提供惰性渲染：先返回文本与元信息，再逐页渲染并流式输出扫描页。"""
        document, scanned_pages = self._prepare(item, config, render_scanned_eagerly=False)
        embedded_only = tuple(document.images)
        total_images = len(embedded_only) + len(scanned_pages)

        def _iter_images() -> Iterator[ParsedImage]:
            yield from embedded_only
            if not scanned_pages:
                return
            import pymupdf

            dpi = int(getattr(config, "pdf_render_dpi", 200))
            quality = int(getattr(config, "pdf_jpeg_quality", 85))
            doc = pymupdf.open(stream=item.content, filetype="pdf")
            try:
                for page_idx, fname, ref in scanned_pages:
                    jpg_bytes = _render_page_jpeg(doc[page_idx], dpi=dpi, quality=quality)
                    yield ParsedImage(
                        filename=fname,
                        original_ref=ref,
                        mime_type="image/jpeg",
                        storage_key="",
                        data=jpg_bytes,
                    )
            finally:
                doc.close()

        # 流式对象将图像通过迭代器逐帧输出，document.images 置空以防重复发送
        stream_doc = replace(document, images=())
        return ParsedPdfStream(
            document=stream_doc,
            image_count=total_images,
            images=_iter_images(),
        )
