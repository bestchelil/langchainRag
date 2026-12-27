"""核心基础设施端口协议（Ports）。

将向量存储、词法/混合向量存储、Embedding、Reranker 与大模型对话能力抽象为
Python Protocol，使上层检索与问答编排彻底解耦具体 SDK（Milvus/OpenAI/LangChain），
同时便于在单元测试中用轻量 Fake 实现替换。
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol


class EmbeddingProvider(Protocol):
    """文本向量化后端协议。"""

    def embed_documents(self, texts: Sequence[str]) -> Sequence[Sequence[float]]: ...

    def embed_query(self, text: str) -> Sequence[float]: ...


class VectorStore(Protocol):
    """多知识库隔离向量存储协议（Dense 基础契约）。"""

    def ensure_collection(self) -> None: ...

    def upsert(self, *, records: Sequence[dict]) -> None: ...

    def search(
        self,
        *,
        vector: Sequence[float],
        top_k: int,
        filters: Mapping[str, str | int],
    ) -> Sequence[dict]: ...

    def delete_source_vectors(self, *, knowledge_base_id: str, source_id: str) -> None: ...

    def delete_stale_generations(self, *, knowledge_base_id: str, keep_generation: int) -> None: ...


class HybridVectorStore(VectorStore, Protocol):
    """支持 Dense + BM25 稀疏检索的混合向量存储协议。"""

    def sparse_search(
        self,
        *,
        query_tokens: str,
        top_k: int,
        filters: Mapping[str, str | int],
    ) -> Sequence[dict]: ...


class RerankerProvider(Protocol):
    """重排器协议：接收候选命中切片，返回按相关性/多样性精排后的列表。"""

    def rerank(
        self,
        *,
        query: str,
        hits: Sequence[Mapping[str, Any]],
        top_k: int,
    ) -> list[dict[str, Any]]: ...


class LLMProvider(Protocol):
    """大模型生成协议：同时支持非流式整段生成与真流式逐 Token 推送。"""

    def generate(self, messages: Sequence[Mapping[str, str]]) -> str: ...

    def stream(self, messages: Sequence[Mapping[str, str]]) -> Iterator[str]: ...


@dataclass(frozen=True)
class ToolDefinition:
    """框架无关的工具 Schema 描述。"""

    name: str
    description: str
    parameters_schema: dict[str, Any]


@dataclass(frozen=True)
class ToolCallRequest:
    """大模型原生返回的结构化工具调用请求。"""

    id: str
    name: str
    args: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ToolAwareResponse:
    """支持原生 Tool Calling 与推理链提取的统一模型响应。"""

    content: str = ""
    tool_calls: list[ToolCallRequest] = field(default_factory=list)
    reasoning_content: str = ""
    invalid_tool_calls: list[dict[str, Any]] = field(default_factory=list)


class ToolCallingLLMProvider(Protocol):
    """支持原生 Function/Tool Calling 的大模型协议。"""

    def invoke_with_tools(
        self,
        messages: Sequence[Mapping[str, Any]],
        tools: Sequence[ToolDefinition],
        *,
        tool_choice: str | None = None,
    ) -> ToolAwareResponse: ...


class GraphStore(Protocol):
    """知识图谱存储与子图检索协议（支持 MySQL 邻接表或未来独立图数据库）。"""

    def save_chunk_graph(
        self,
        *,
        knowledge_base_id: str,
        source_id: str,
        chunk_id: str,
        entities: Sequence[Mapping[str, Any]],
        relations: Sequence[Mapping[str, Any]],
    ) -> dict[str, int]: ...

    def delete_source_graph(
        self,
        *,
        knowledge_base_id: str,
        source_id: str,
    ) -> dict[str, int]: ...

    def clear_kb_graph(self, *, knowledge_base_id: str) -> None: ...

    def search_subgraph(
        self,
        *,
        knowledge_base_id: str,
        query_terms: Sequence[str],
        hops: int = 2,
        limit: int = 20,
        max_relations: int = 50,
        max_source_chunks: int = 20,
    ) -> dict[str, Any]: ...

    def get_overview(
        self,
        *,
        knowledge_base_id: str,
        query: str | None = None,
        limit: int = 120,
        max_relations: int = 400,
        include_isolated: bool = True,
        sort_by: str = "degree",
        source_id: str | None = None,
    ) -> dict[str, Any]: ...
