"""Core infrastructure port protocols for providers and storage backends."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Protocol


class EmbeddingProvider(Protocol):
    """Protocol for text embedding backends."""

    def embed_documents(self, texts: Sequence[str]) -> Sequence[Sequence[float]]: ...

    def embed_query(self, text: str) -> Sequence[float]: ...


class VectorStore(Protocol):
    """Protocol for isolated vector storage backends."""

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
