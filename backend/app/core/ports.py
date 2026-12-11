"""核心基础设施端口协议（Ports）。

将向量存储、词法/混合向量存储、Embedding、Reranker 与大模型对话能力抽象为
Python Protocol，使上层检索与问答编排彻底解耦具体 SDK（Milvus/OpenAI/LangChain），
同时便于在单元测试中用轻量 Fake 实现替换。
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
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
