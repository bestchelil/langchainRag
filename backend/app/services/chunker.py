"""语义切分：把抽取出的纯文本按语义边界切成若干块，供向量化 / 检索使用。

两条路径：
- split_recursive：中文结构感知递归切分（默认，离线、零成本、可单测）。
  按「段落 → 换行 → 句末标点 → 分句 → 从句标点 → 空格」的优先级逐级切，
  再按 chunk_size 合并、加 overlap。对技术文档类中文文本已足够贴合语义边界。
- split_semantic：基于嵌入相似度的「真·语义切割」（可选，需外部 embedding）。
  计算相邻句的余弦相似度，在相似度显著下降处断开。
"""

import math
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from backend.app.services.extractor import Block

# 中文结构感知切分用的分隔符，按优先级从高到低排列。
_SEPARATORS = ["\n\n", "\n", "。", "！", "？", "；", "，", "、", " "]

# 句末标点（语义切分时的断句依据）。
_SENTENCE_END_RE = re.compile(r"(?<=[。！？!?；;\n])")


@dataclass(frozen=True)
class Chunk:
    """一个切分块：seq 从 0 开始；token_count 为估算值，仅作元数据。"""

    seq: int
    content: str
    token_count: int


def estimate_tokens(text: str) -> int:
    """先粗略的计算token数：中文按字、连续 ASCII 词按词，仅用于上限/成本估算"""

    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    ascii_words = len(re.findall(r"[A-Za-z0-9_]+", text))
    return cjk + ascii_words


def _recursive_split(text: str, separators: list[str]) -> list[str]:
    """按分隔符优先级逐级切分；切分时保留分隔符，避免丢失句末标点。"""

    if not separators:
        return [text]

    sep = separators[0]

    parts = text.split(sep)
    if len(parts) == 1:
        return _recursive_split(text, separators[1:])
    result: list[str] = []

    for i, part in enumerate(parts):
        if not part:
            continue
        if i < len(parts) - 1:
            part += sep  # 分隔符挂在前一片尾部
        result.extend(_recursive_split(part, separators[1:]))
    return result


def _hard_split_long(text: str, size: int) -> list[str]:
    """把超长单片硬切成 size 长度的小片（兜底，正常文本不会触发）。"""
    if not text:
        return []
    return [text[i : i + size] for i in range(0, len(text), size)]


def split_recursive(text: str, chunk_size: int, overlap: int = 50) -> list[Chunk]:
    """结构感知递归切分（默认路径）。chunk_size / overlap 单位为字符。"""
    # 先把每个超长单片硬切成 chunk_size - overlap，给「重叠」预留空间。
    max_piece = max(chunk_size - overlap, 1)
    flat: list[str] = []
    for piece in _recursive_split(text, _SEPARATORS):
        flat.extend(_hard_split_long(piece, max_piece))

    chunks: list[str] = []
    buf = ""

    for piece in flat:
        if not buf:
            buf = piece
            continue
        if len(buf) + len(piece) <= chunk_size:
            buf += piece
        else:
            chunks.append(buf)
            # 重叠：新块从上一块尾部借 overlap 字符开始
            tail = buf[-overlap:] if overlap > 0 and len(buf) > overlap else ""
            buf = tail + piece
    if buf:
        chunks.append(buf)

    return [Chunk(seq=i, content=c, token_count=estimate_tokens(c)) for i, c in enumerate(chunks)]


def _split_sentences(text: str) -> list[str]:
    """按句末标点/换行断句，保留标点，丢弃纯空白片。"""
    out: list[str] = []
    for piece in _SENTENCE_END_RE.split(text):
        piece = piece.strip()
        if piece:
            out.append(piece)
    return out


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    """
    计算两个向量的余弦相似度。
    """
    if not a or not b:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def split_semantic(
    text: str,
    embed: Callable[[list[str]], list[list[float]]],
    threshold: float = 0.6,
    min_chunk_chars: int = 100,
) -> list[Chunk]:
    """基于嵌入相似度的语义切分：相邻句余弦相似度低于 threshold 处断开。

    embed 接收句子列表，返回等长向量列表（与 provider 解耦）。
    """
    sentences = _split_sentences(text)
    if not sentences:
        return []
    if len(sentences) == 1:
        return [Chunk(seq=0, content=sentences[0], token_count=estimate_tokens(sentences[0]))]

    vectors = embed(sentences)
    if len(vectors) != len(sentences):
        raise ValueError("embed 返回的向量数量与句子数量不一致")

    sims = [_cosine(vectors[i], vectors[i + 1]) for i in range(len(sentences) - 1)]

    chunks: list[str] = []
    buf = sentences[0]  # 假设外部已初始化首句

    for i, sim in enumerate(sims):  # sims 长度应为 len(sentences)-1
        if sim < threshold and len(buf) >= min_chunk_chars:
            chunks.append(buf)  # 满足“语义转折 + 够长”才切
            buf = sentences[i + 1]
        else:
            buf += sentences[i + 1]

    # ↓↓↓ 移到循环外
    if buf:  # flush 最后剩余的一段
        chunks.append(buf)

    return [Chunk(seq=i, content=c, token_count=estimate_tokens(c)) for i, c in enumerate(chunks)]


def chunk_text(
    text: str,
    chunk_size: int = 500,
    overlap: int = 50,
    embed: Callable[[list[str]], list[list[float]]] | None = None,
) -> list[Chunk]:
    """统一入口：不传 embed 走结构感知递归切分，传了走语义切分。"""
    if embed is not None:
        return split_semantic(text, embed)
    return split_recursive(text, chunk_size=chunk_size, overlap=overlap)


# ---------------------------------------------------------------------------
# 两级切分（父子块，docs/11）：父块管上下文，子块管召回
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ChildChunk:
    """子块：参与向量 + BM25 双路召回。seq 为全文档子块连续序号（跨父块）。

    block_type/page/bbox/anchor_id 为来源定位元数据（docs/12 A 档）：
    仅版面感知路径（chunk_blocks）填充，纯文本路径（chunk_parent_child）为 None。
    """

    seq: int
    parent_seq: int  # 所属父块的序号
    content: str
    token_count: int
    block_type: str | None = None
    page: int | None = None
    bbox: tuple[float, float, float, float] | None = None
    anchor_id: str | None = None
    source_metadata: dict | None = None


@dataclass(frozen=True)
class ParentChunk:
    """父块：检索命中子块后展开取回的上下文单元。不进 Milvus，只存 MySQL。"""

    seq: int
    content: str
    token_count: int
    children: tuple[ChildChunk, ...]
    block_type: str | None = None
    page: int | None = None
    bbox: tuple[float, float, float, float] | None = None
    anchor_id: str | None = None
    source_metadata: dict | None = None


def chunk_parent_child(
    text: str,
    *,
    parent_size: int = 1200,
    parent_overlap: int = 0,
    child_size: int = 250,
    child_overlap: int = 50,
) -> list[ParentChunk]:
    """两级切分：先切父块（不重叠），再在每个父块内部切子块（带重叠）。

    为什么父块不重叠：父块要按预算拼接进同一个上下文，重叠会产生重复段落。
    为什么子块要重叠：子块是召回单元，边界处的 50 字重叠保证跨块的表述不断句。
    """
    parents = split_recursive(text, chunk_size=parent_size, overlap=parent_overlap)

    result: list[ParentChunk] = []
    child_seq = 0  # 全文档连续的子块序号（跨父块稳定坐标）
    for parent in parents:
        raw_children = split_recursive(parent.content, chunk_size=child_size, overlap=child_overlap)
        children = tuple(
            ChildChunk(
                seq=child_seq + i,  # 子块序号全文档连续，而非在父块内重新从 0 编号
                parent_seq=parent.seq,
                content=child.content,
                token_count=child.token_count,
            )
            for i, child in enumerate(raw_children)
        )
        child_seq += len(children)
        result.append(
            ParentChunk(
                seq=parent.seq,
                content=parent.content,
                token_count=parent.token_count,
                children=children,
            )
        )
    return result


def serialize_bbox(bbox: tuple[float, float, float, float] | None) -> str | None:
    """把 bbox 4 元组序列化为 "x0,y0,x1,y1"（保留 2 位小数），无坐标返回 None。"""
    if not bbox:
        return None
    return ",".join(f"{v:.2f}" for v in bbox)


def _split_code_lines(text: str, size: int) -> list[str]:
    """按换行把代码切成 ≤size 的组，保留整行（不打碎缩进/换行）。

    单行超长时保持整行不截断（代码语义优先于长度上限，v1 权衡）。
    """
    groups: list[str] = []
    buf = ""
    for line in text.split("\n"):
        if not buf:
            buf = line
            continue
        if len(buf) + 1 + len(line) <= size:
            buf += "\n" + line
        else:
            groups.append(buf)
            buf = line
    if buf:
        groups.append(buf)
    return groups


def chunk_blocks(
    blocks: Sequence[Block],
    *,
    parent_size: int = 1200,
    parent_overlap: int = 0,
    child_size: int = 250,
    child_overlap: int = 50,
) -> list[ParentChunk]:
    """按版面块边界的两级切分（版面感知，docs/12 A 档基础闭环）。

    与 chunk_parent_child 的差异：块边界不可跨越——
    - text 块：在块内复用 split_recursive 做父/子两级切分（一个 text 块可拆出多个
      父块，它们沿用该块的 page/bbox，来源定位不丢）。
    - image 块：整块保留为一个父块；无文本的图片块不产生子块（不送 embedding），
      仅以空父块行记录其 page/bbox，供后续资产关联。
    - table 块：整块保留为一个父块 = 一个子块（本阶段不切表格内部，也不做表格识别）。

    子块 seq 全文档连续（跨父块稳定坐标），与 chunk_parent_child 语义一致。
    """
    result: list[ParentChunk] = []
    parent_seq = 0
    child_seq = 0

    for blk in blocks:
        btype = blk.block_type
        text = (blk.text or "").strip()

        if btype == "text":
            if not text:
                continue  # 空白文本块（页眉/页脚残留等）跳过，不产生 chunk
            for p in split_recursive(text, chunk_size=parent_size, overlap=parent_overlap):
                raw_children = split_recursive(
                    p.content, chunk_size=child_size, overlap=child_overlap
                )
                children = tuple(
                    ChildChunk(
                        seq=child_seq + i,
                        parent_seq=parent_seq,
                        content=c.content,
                        token_count=c.token_count,
                        block_type=btype,
                        page=blk.page,
                        bbox=blk.bbox,
                        anchor_id=blk.anchor_id,
                    )
                    for i, c in enumerate(raw_children)
                )
                child_seq += len(children)
                result.append(
                    ParentChunk(
                        seq=parent_seq,
                        content=p.content,
                        token_count=p.token_count,
                        children=children,
                        block_type=btype,
                        page=blk.page,
                        bbox=blk.bbox,
                        anchor_id=blk.anchor_id,
                    )
                )
                parent_seq += 1
            continue

        # image：无 OCR，占位文本不视为内容 —— 只记来源（page/bbox），不切分、不送 embedding
        if btype == "image":
            result.append(
                ParentChunk(
                    seq=parent_seq,
                    content="",
                    token_count=0,
                    children=(),
                    block_type=btype,
                    page=blk.page,
                    bbox=blk.bbox,
                    anchor_id=blk.anchor_id,
                )
            )
            parent_seq += 1
            continue

        # code：verbatim 保留，父块完整、子块按换行切（不打碎缩进/换行）
        if btype == "code":
            if not text:
                continue
            children = tuple(
                ChildChunk(
                    seq=child_seq + i,
                    parent_seq=parent_seq,
                    content=group,
                    token_count=estimate_tokens(group),
                    block_type=btype,
                    page=blk.page,
                    bbox=blk.bbox,
                    anchor_id=blk.anchor_id,
                )
                for i, group in enumerate(_split_code_lines(text, child_size))
            )
            child_seq += len(children)
            result.append(
                ParentChunk(
                    seq=parent_seq,
                    content=text,
                    token_count=estimate_tokens(text),
                    children=children,
                    block_type=btype,
                    page=blk.page,
                    bbox=blk.bbox,
                    anchor_id=blk.anchor_id,
                )
            )
            parent_seq += 1
            continue

        # table / 其它非文本块：有文本则整块保留为 1 父块 = 1 子块，无文本跳过
        if not text:
            continue

        child = ChildChunk(
            seq=child_seq,
            parent_seq=parent_seq,
            content=text,
            token_count=estimate_tokens(text),
            block_type=btype,
            page=blk.page,
            bbox=blk.bbox,
            anchor_id=blk.anchor_id,
        )
        child_seq += 1
        result.append(
            ParentChunk(
                seq=parent_seq,
                content=text,
                token_count=child.token_count,
                children=(child,),
                block_type=btype,
                page=blk.page,
                bbox=blk.bbox,
                anchor_id=blk.anchor_id,
            )
        )
        parent_seq += 1

    return result
