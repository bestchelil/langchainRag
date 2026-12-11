"""文档文本抽取：把已落盘的 txt/pdf/docx 抽成纯文本，供切分/向量化使用。

版面块抽取（extract_blocks）：对 PDF 用 PyMuPDF 按版面块返回带坐标的结构化结果，
供「版面感知切分」使用；纯文本路径（extract_text）保持不变，作为兜底。

自 v2 起，extract_text 的 pdf 分支改用 PyMuPDF（原 pypdf），并给 extract_blocks
增加标题（title）与代码（code）两类轻量启发式分类，替换原先只分 text/image 的
粗粒度结果。分类只依赖文本层与字体名，不引入 OCR/版面模型，速度保持毫秒级。
"""

import re
from dataclasses import dataclass
from pathlib import Path

from docx import Document


@dataclass(frozen=True)
class Block:
    """一个版面块：page/bbox/block_type 为来源定位元数据，text 为块内文本。

    - page：1-based 页码（无坐标信息时为 None，不伪造）。
    - bbox：4 元组 (x0, y0, x1, y1)，PyMuPDF 未旋转页面坐标（pt，原点左上，
      y 向下）。展示旋转页面时须应用页面旋转矩阵；子块继承整块范围，非逐字定位。
    - block_type："text" / "image" / "title" / "code"。"title" 与 "code" 由
      启发式规则从文本/字体推断，非版面模型结果，允许误判；"table" 不单独识别
      （表格文字落入 text 块，按阅读顺序保留）。
    - anchor_id：图/表/代码的编号锚点（本阶段无可靠依据，恒为 None，预留字段）。
    """

    page: int | None
    bbox: tuple[float, float, float, float] | None
    block_type: str
    text: str
    anchor_id: str | None = None


# ---------------------------------------------------------------------------
# 文本分类启发式（供 extract_blocks 与 pdfchain_adapter 共用）
# ---------------------------------------------------------------------------

# 标题编号正则 + 图表题过滤。
_RE_LEVEL1 = re.compile(r"^第\s*[0-9一二三四五六七八九十百千]+\s*[章篇讲]")
_RE_LEVEL3 = re.compile(r"^\d+\.\d+\.\d+")
_RE_LEVEL2 = re.compile(r"^\d+\.\d+")
_RE_CAPTION = re.compile(r"^[图表]\s*\d")

# C 代码强特征（unstructured 不产出 Code 类别，代码被识别成 NarrativeText/UncategorizedText）。
_RE_CODE_STRONG = [
    re.compile(r"\b(void|int|char|float|double|long|short|unsigned|signed)\s+\w+\s*\([^;{}]*\)\s*\{?"),
    re.compile(r"\b(uint8_t|uint16_t|uint32_t|int8_t|int16_t|int32_t|size_t|bool)\b"),
    re.compile(r"\b(static|const|volatile|struct|typedef|enum)\b"),
    re.compile(r"\blv_[a-z_0-9]+\s*\("),
    re.compile(r"\bHAL_[A-Z_0-9]+\s*\("),
    re.compile(r"->"),
    re.compile(r"\bfor\s*\(|\bwhile\s*\("),
]

# 中文字符（用于区分「代码语句」与「解释性正文」，正文以中文为主）。
_HAN = re.compile(r"[\u4e00-\u9fff]")

# 等宽字体名（代码块字体特征，命中任一即视为代码候选）。
_MONO_FONT = re.compile(r"mono|courier|consol|menlo|fira.?code|source.?code", re.IGNORECASE)


def heading_level(text: str) -> int | None:
    """用编号正则推断标题层级。返回 1（第X章）/ 2（X.Y）/ 3（X.Y.Z）；
    无法识别或为图表题（图 X / 表 X）时返回 None。"""
    t = (text or "").strip()
    if not t:
        return None
    if _RE_CAPTION.match(t):
        return None
    if _RE_LEVEL1.match(t):
        return 1
    if _RE_LEVEL3.match(t):
        return 3
    if _RE_LEVEL2.match(t):
        return 2
    return None


def looks_like_code(text: str) -> bool:
    """启发式判断一段文本是否为 C 代码。预处理器指令为强信号；其余需多个特征
    组合（或函数体花括号 / 多行分号结尾）才判为代码，避免误伤解释性正文。"""
    t = (text or "").strip()
    if not t:
        return False
    if re.search(
        r"^[ \t]*#\s*(include|define|if|ifdef|ifndef|endif|pragma|elif|else)\b",
        t,
        re.MULTILINE,
    ):
        # 行首预处理器指令是强信号（排除「将 #if 0 改成 #if 1」这类中文说明）
        return True
    hits = sum(1 for p in _RE_CODE_STRONG if p.search(t))
    if hits >= 2:
        return True
    if hits >= 1 and "{" in t and "}" in t:
        return True
    # 单行 C 声明/语句：含类型/修饰符 + 分号结尾 + 无中文（避免误伤「static 关键字」等正文）
    if hits >= 1 and t.rstrip().endswith(";") and not _HAN.search(t):
        return True
    lines = [ln for ln in t.splitlines() if ln.strip()]
    if hits >= 1 and len(lines) >= 2:
        semis = sum(1 for ln in lines if ln.rstrip().endswith(";"))
        if semis >= 2:
            return True
    return False


def _is_mono_font(font: str) -> bool:
    """判断字体名是否为等宽字体（代码块的字体特征）。"""
    return bool(_MONO_FONT.search(font or ""))


def _map_block_type(raw: int) -> str:
    """把 PyMuPDF 的数值块类型映射为语义块类型（get_text("blocks") 兼容接口）。

    PyMuPDF block_type：0=text、1=image（其余值少见，统一按 text 处理）。
    此映射只区分「文本 / 图片」两类；title/code 由 _classify_block 用
    编号正则 + 字体启发式进一步细分，不在此映射范围内。
    """
    return "image" if raw == 1 else "text"


# ---------------------------------------------------------------------------
# 抽取入口
# ---------------------------------------------------------------------------


def extract_text(stored_path: Path, ext: str) -> str:
    """把已落盘文档抽取为纯文本。ext 为小写扩展名。"""

    ext = ext.lower()
    if ext == "txt":
        return stored_path.read_text(encoding="utf-8", errors="replace")
    if ext == "pdf":
        import pymupdf  # 延迟导入：非 pdf 路径不依赖 PyMuPDF

        doc = pymupdf.open(str(stored_path))
        try:
            return "\n".join(str(page.get_text()) for page in doc)
        finally:
            doc.close()
    if ext == "docx":
        doc = Document(str(stored_path))
        return "\n".join(p.text for p in doc.paragraphs)
    if ext == "doc":
        # 老 .doc 是 OLE2 二进制，pypdf/python-docx 都不支持；
        # 生产可上 antiword / LibreOffice 转换，本阶段返回空并记录即可。
        return ""
    raise ValueError(f"无法抽取文本的类型: {ext}")


def _classify_block(text: str, fonts: set[str]) -> str:
    """对单个版面块做轻量分类：title / code / text。

    - title：编号正则命中（1.1、2.3.1、第X章），图表题（图/表 X）排除。
    - code：等宽字体，或文本内容命中 C 代码启发式。
    - 其余归 text。
    """
    if heading_level(text) is not None:
        return "title"
    if any(_is_mono_font(f) for f in fonts) or looks_like_code(text):
        return "code"
    return "text"


# 相邻 code 块合并的最大纵向间距（pt）。PyMuPDF 把代码按行拆成独立块，
# 代码行间距通常 < 12pt、段内空行约 20pt，故用 30pt 兜住整段代码而不跨段。
_CODE_MERGE_GAP = 30.0


def _merge_adjacent_code(blocks: list[Block]) -> list[Block]:
    """把同页且纵向相邻的 code 块合并为整段代码块（PyMuPDF 按行拆块）。

    只合并 code→code 相邻对，不跨页、不跨其它类型块；text/image/title 原样保留。
    """
    merged: list[Block] = []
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
            merged[-1] = Block(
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


def extract_blocks(stored_path: Path, ext: str) -> list[Block]:
    """把 PDF 按版面块抽取为结构化 Block（page/bbox/block_type/text）。

    - 仅支持 pdf；其它类型返回空列表，调用方应回退 extract_text() 纯文本路径。
    - 使用 get_text("dict")：比 get_text("blocks") 多返回字体信息，用于
      title/code 启发式分类；仍按 PyMuPDF 内部块顺序返回（不承诺多栏阅读顺序）。
    - block_type 取值：text / image / title / code（"table" 不单独识别，
      表格文字按阅读顺序落入 text 块）。
    - 图片块（type==1）的 text 置空，避免把图片元信息当文本内容。
    """
    if ext.lower() != "pdf":
        return []

    import pymupdf  # 延迟导入：txt/docx 路径不依赖 PyMuPDF

    doc = pymupdf.open(str(stored_path))
    try:
        blocks: list[Block] = []
        flags = pymupdf.TEXT_PRESERVE_WHITESPACE | pymupdf.TEXT_PRESERVE_IMAGES
        for page_no, page in enumerate(doc):
            page_num = page_no + 1
            raw = page.get_text("dict", flags=flags)
            if not isinstance(raw, dict):
                continue
            for blk in raw.get("blocks", []):
                raw_bbox = blk.get("bbox", (0, 0, 0, 0))
                bbox: tuple[float, float, float, float] = (
                    float(raw_bbox[0]),
                    float(raw_bbox[1]),
                    float(raw_bbox[2]),
                    float(raw_bbox[3]),
                )
                if blk.get("type") == 1:  # image 块
                    blocks.append(
                        Block(page=page_num, bbox=bbox, block_type="image", text="")
                    )
                    continue
                lines = blk.get("lines", [])
                spans = [sp for ln in lines for sp in ln.get("spans", [])]
                if not spans:
                    continue
                # 保留换行结构：line 之间用 "\n" 拼接（代码块依赖多行结构）。
                text = "\n".join(
                    "".join(sp.get("text", "") for sp in ln.get("spans", []))
                    for ln in lines
                )
                if not text.strip():
                    continue
                fonts = {sp.get("font", "") for sp in spans}
                btype = _classify_block(text, fonts)
                blocks.append(
                    Block(page=page_num, bbox=bbox, block_type=btype, text=text)
                )
        return _merge_adjacent_code(blocks)
    finally:
        doc.close()
