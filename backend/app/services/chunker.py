"""语义切分：把抽取出的纯文本按语义边界切成若干块，供向量化 / 检索使用。

两条路径：
- split_recursive：中文结构感知递归切分（默认，离线、零成本、可单测）。
  按「段落 → 换行 → 句末标点 → 分句 → 从句标点 → 空格」的优先级逐级切，
  再按 chunk_size 合并、加 overlap。对政策类中文文本已足够贴合语义边界。
- split_semantic：基于嵌入相似度的「真·语义切割」（可选，需外部 embedding）。
  计算相邻句的余弦相似度，在相似度显著下降处断开。
"""

import math
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass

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
