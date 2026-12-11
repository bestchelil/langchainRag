"""docparser 标准化输入/输出数据契约。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class SourceSpan:
    """Markdown 中一段字符区间与原文档位置的映射（兼容 WeKnora SourceBlock）。"""

    start: int
    end: int
    locator_json: str


@dataclass(frozen=True)
class ParsedBlock:
    """结构化版面/语义块，保留块类型与坐标供调试或后续增强使用。"""

    block_type: Literal["text", "title", "code", "table", "image"]
    content: str
    page: int | None = None
    bbox: tuple[float, float, float, float] | None = None
    heading_level: int | None = None
    start: int = 0
    end: int = 0


@dataclass(frozen=True)
class ParsedImage:
    """抽取出的图片二进制资产。"""

    filename: str
    original_ref: str
    mime_type: str
    storage_key: str
    data: bytes


@dataclass(frozen=True)
class ParsedDocument:
    """docparser 对外返回的唯一标准产物。"""

    markdown: str
    metadata: dict[str, str]
    sources: tuple[SourceSpan, ...]
    images: tuple[ParsedImage, ...]
    blocks: tuple[ParsedBlock, ...] = ()
    source_sha256: str | None = None
