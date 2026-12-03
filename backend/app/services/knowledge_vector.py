"""Experimental isolated vector contracts; NOT safe for production integration.

No concrete vector-store or embedding client is constructed here. Index writes
are not atomic with SQL and stale entries are not deleted. Model identity is
caller-supplied and must uniquely identify the actual embedding space. Do not
expose these functions via API or run against a real collection until lifecycle,
authorization, and reconciliation are implemented.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.db.knowledge_models import KnowledgeChunk, KnowledgeSource


class KnowledgeVectorError(RuntimeError):
    """Indexing or retrieval could not be verified safely."""


class EmbeddingBackend(Protocol):
    def embed_documents(self, texts: Sequence[str]) -> Sequence[Sequence[float]]: ...

    def embed_query(self, text: str) -> Sequence[float]: ...


class VectorBackend(Protocol):
    def upsert(self, *, records: Sequence[dict]) -> None: ...

    def search(
        self,
        *,
        vector: Sequence[float],
        top_k: int,
        filters: dict[str, str],
    ) -> Sequence[dict]: ...


@dataclass(frozen=True)
class KnowledgeSearchHit:
    chunk: KnowledgeChunk
    source: KnowledgeSource
    score: float


def index_knowledge_base(
    session: Session,
    *,
    knowledge_base_id: str,
    embeddings: EmbeddingBackend,
    backend: VectorBackend,
    dimension: int,
    embedding_model_id: str,
) -> int:
    """Embed and upsert all chunks belonging to one KB, verifying ownership first."""
    _validate_model_id(embedding_model_id)
    _validate_dimension(dimension)
    if not isinstance(knowledge_base_id, str) or not knowledge_base_id.strip():
        raise ValueError("knowledge base is required")
    rows = list(
        session.execute(
            select(KnowledgeChunk, KnowledgeSource)
            .join(KnowledgeSource, KnowledgeChunk.source_id == KnowledgeSource.id)
            .where(KnowledgeSource.knowledge_base_id == knowledge_base_id)
            .order_by(KnowledgeSource.id, KnowledgeChunk.sequence)
        ).all()
    )
    if not rows:
        return 0

    vectors = embeddings.embed_documents([chunk.content for chunk, _ in rows])
    if len(vectors) != len(rows):
        raise KnowledgeVectorError("embedding count does not match chunks")
    records = []
    for (chunk, source), vector in zip(rows, vectors, strict=True):
        _validate_vector(vector, dimension)
        records.append(
            {
                # Include the embedding space in the primary key; otherwise a
                # second model silently overwrites the first model's vector.
                "id": _vector_record_id(
                    knowledge_base_id=source.knowledge_base_id,
                    embedding_model_id=embedding_model_id,
                    chunk_id=chunk.id,
                ),
                "knowledge_base_id": source.knowledge_base_id,
                "embedding_model_id": embedding_model_id,
                "source_id": source.id,
                "chunk_id": chunk.id,
                "content": chunk.content,
                "vector": list(vector),
            }
        )
    backend.upsert(records=records)
    return len(records)


def search_knowledge_base(
    session: Session,
    *,
    knowledge_base_id: str,
    query: str,
    embeddings: EmbeddingBackend,
    backend: VectorBackend,
    dimension: int,
    embedding_model_id: str,
    top_k: int = 5,
) -> list[KnowledgeSearchHit]:
    """Search with mandatory KB and model filters; verify every returned hit."""
    _validate_model_id(embedding_model_id)
    _validate_dimension(dimension)
    if not isinstance(knowledge_base_id, str) or not knowledge_base_id.strip():
        raise ValueError("knowledge base is required")
    if not isinstance(query, str) or not query.strip():
        raise ValueError("query must not be empty")
    if isinstance(top_k, bool) or not isinstance(top_k, int) or not 1 <= top_k <= 100:
        raise ValueError("top_k must be between 1 and 100")
    query_vector = embeddings.embed_query(query)
    _validate_vector(query_vector, dimension)
    records = backend.search(
        vector=list(query_vector),
        top_k=top_k,
        filters={"knowledge_base_id": knowledge_base_id, "embedding_model_id": embedding_model_id},
    )

    if len(records) > top_k:
        raise KnowledgeVectorError("backend returned too many hits")
    hits: list[KnowledgeSearchHit] = []
    seen: set[str] = set()
    for record in records:
        if not isinstance(record, dict):
            raise KnowledgeVectorError("backend returned malformed hit")
        chunk_id = record.get("chunk_id")
        record_kb_id = record.get("knowledge_base_id")
        if not isinstance(chunk_id, str) or not chunk_id or chunk_id in seen:
            raise KnowledgeVectorError("backend returned invalid or duplicate chunk ID")
        if record_kb_id != knowledge_base_id:
            raise KnowledgeVectorError("backend returned cross-knowledge-base hit")
        if record.get("embedding_model_id") != embedding_model_id:
            raise KnowledgeVectorError("backend returned mismatched embedding model hit")
        seen.add(chunk_id)
        row = session.execute(
            select(KnowledgeChunk, KnowledgeSource)
            .join(KnowledgeSource, KnowledgeChunk.source_id == KnowledgeSource.id)
            .where(
                KnowledgeChunk.id == chunk_id,
                KnowledgeSource.knowledge_base_id == knowledge_base_id,
            )
        ).first()
        if row is None:
            raise KnowledgeVectorError("vector hit is not a member of requested knowledge base")
        chunk, source = row
        if record.get("source_id") != source.id or record.get("content") != chunk.content:
            raise KnowledgeVectorError("vector hit does not match authoritative chunk")
        score = record.get("score")
        if (
            isinstance(score, bool)
            or not isinstance(score, (int, float))
            or not math.isfinite(score)
        ):
            raise KnowledgeVectorError("backend returned invalid score")
        hits.append(KnowledgeSearchHit(chunk=chunk, source=source, score=float(score)))
    return hits


def _vector_record_id(*, knowledge_base_id: str, embedding_model_id: str, chunk_id: str) -> str:
    payload = json.dumps(
        [knowledge_base_id, embedding_model_id, chunk_id], ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _validate_model_id(embedding_model_id: str) -> None:
    if not isinstance(embedding_model_id, str) or not embedding_model_id.strip():
        raise ValueError("embedding model identity is required")


def _validate_dimension(dimension: int) -> None:
    if isinstance(dimension, bool) or not isinstance(dimension, int) or dimension <= 0:
        raise ValueError("dimension must be a positive integer")


def _validate_vector(vector: Sequence[float], dimension: int) -> None:
    try:
        values = list(vector)
    except TypeError as exc:
        raise KnowledgeVectorError("embedding is not a vector") from exc
    if len(values) != dimension:
        raise KnowledgeVectorError("embedding dimension mismatch")
    if any(
        isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
        for value in values
    ):
        raise KnowledgeVectorError("embedding contains invalid values")
