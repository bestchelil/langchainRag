"""检索编排层标准数据契约（Phase 3，预留 Phase 4 GraphRAG 融合槽位）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

RetrievalMode = Literal["hybrid", "dense", "sparse"]


@dataclass
class EvidenceChunk:
    """子块级检索与重排命中证据，完整保留双路原始得分与排名。"""

    chunk_id: str
    source_id: str
    knowledge_base_id: str
    filename: str
    sequence: int
    parent_id: str | None
    parent_sequence: int | None
    content: str
    page: int | None = None
    block_type: str | None = None
    locators: list[dict[str, Any]] = field(default_factory=list)
    dense_score: float | None = None
    dense_rank: int | None = None
    sparse_score: float | None = None
    sparse_rank: int | None = None
    rrf_score: float | None = None
    rerank_score: float | None = None
    score: float = 0.0
    rank: int = 0
    retrieval_channels: list[str] = field(default_factory=list)
    graph_score: float | None = None

    def to_gate_dict(self) -> dict[str, Any]:
        """转换为澄清门控模块（query_gate）使用的轻量字典视图。"""
        return {
            "chunk_id": self.chunk_id,
            "source_id": self.source_id,
            "knowledge_base_id": self.knowledge_base_id,
            "filename": self.filename,
            "content": self.content,
            "dense_rank": self.dense_rank,
            "sparse_rank": self.sparse_rank,
            "rrf_score": self.rrf_score,
            "rerank_score": self.rerank_score,
        }


@dataclass
class ContextBlock:
    """按父块去重并经字符预算裁剪后的上下文单元，直接组装进大模型 Prompt。"""

    block_id: str
    parent_id: str | None
    source_id: str
    knowledge_base_id: str
    filename: str
    sequence: int
    content: str
    truncated: bool = False
    hit_child_ids: list[str] = field(default_factory=list)
    hit_child_seqs: list[int] = field(default_factory=list)
    page: int | None = None
    block_type: str | None = None
    locators: list[dict[str, Any]] = field(default_factory=list)
    score: float = 0.0


@dataclass
class CitationItem:
    """推送给前端 SSE `citation` 事件及落库 `ChatMessage.citations` 的标准引用。"""

    index: int
    chunk_id: str
    source_id: str
    knowledge_base_id: str
    filename: str
    page: int | None
    sequence: int
    content: str
    parent_content: str | None = None
    score: float = 0.0
    dense_score: float | None = None
    sparse_score: float | None = None
    rrf_score: float | None = None
    rerank_score: float | None = None
    locators: list[dict[str, Any]] = field(default_factory=list)
    retrieval_channels: list[str] = field(default_factory=list)
    graph_score: float | None = None

    def to_dict(self) -> dict[str, Any]:
        """序列化为 JSON 友好字典，供 SSE 事件和数据库 JSON 字段使用。"""
        data: dict[str, Any] = {
            "index": self.index,
            "chunk_id": self.chunk_id,
            "source_id": self.source_id,
            "knowledge_base_id": self.knowledge_base_id,
            "filename": self.filename,
            "page": self.page,
            "sequence": self.sequence,
            "content": self.content,
            "score": round(float(self.score), 6),
            "locators": self.locators,
        }
        if self.parent_content is not None:
            data["parent_content"] = self.parent_content
        if self.dense_score is not None:
            data["dense_score"] = round(float(self.dense_score), 6)
        if self.sparse_score is not None:
            data["sparse_score"] = round(float(self.sparse_score), 6)
        if self.rrf_score is not None:
            data["rrf_score"] = round(float(self.rrf_score), 6)
        if self.rerank_score is not None:
            data["rerank_score"] = round(float(self.rerank_score), 6)
        if self.graph_score is not None:
            data["graph_score"] = round(float(self.graph_score), 6)
        if self.retrieval_channels:
            data["retrieval_channels"] = list(self.retrieval_channels)
        return data


@dataclass(frozen=True)
class RetrievalOptions:
    """单次检索可覆盖参数；None 表示回退到 KB retrieval_config 或全局 Settings。"""

    top_k: int | None = None
    recall_k: int | None = None
    rrf_k: int | None = None
    budget_chars: int | None = None
    mode: RetrievalMode = "hybrid"
    expand_parents: bool = True
    rerank_enabled: bool | None = None
    graph_enabled: bool | None = None
    graph_hops: int | None = None
    graph_budget_ratio: float | None = None


@dataclass
class EvidenceBundle:
    """统一检索输出包（Phase 3 为纯 RAG；Phase 4 将在此填充 graph_triples/summary）。"""

    query: str
    knowledge_base_ids: list[str]
    evidence_chunks: list[EvidenceChunk] = field(default_factory=list)
    context_blocks: list[ContextBlock] = field(default_factory=list)
    citations: list[CitationItem] = field(default_factory=list)
    context_chars: int = 0
    budget_chars: int = 4000
    retrieval_meta: dict[str, Any] = field(default_factory=dict)
    # Phase 4 GraphRAG 预留槽位：保持默认空值，Phase 4 无需改问答契约即可直接注入。
    graph_triples: list[dict[str, Any]] = field(default_factory=list)
    graph_summary: str = ""
