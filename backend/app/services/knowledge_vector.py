"""Isolated KB vector indexing and retrieval with KB/model/generation isolation."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from backend.app.config import Settings
from backend.app.core.ports import EmbeddingProvider, VectorStore
from backend.app.services.reranker import rerank_hits
from backend.app.services.tokenizer_zh import tokenize_zh
from backend.db.knowledge_models import KnowledgeBase, KnowledgeChunk, KnowledgeSource

EmbeddingBackend = EmbeddingProvider
VectorBackend = VectorStore


class KnowledgeVectorError(RuntimeError):
    """Indexing or retrieval could not be verified safely."""


@dataclass(frozen=True)
class KnowledgeSearchHit:
    chunk: KnowledgeChunk
    source: KnowledgeSource
    score: float
    parent_content: str | None = None


def _chunk_embedding_text(chunk: KnowledgeChunk, source: KnowledgeSource) -> str:
    locators = chunk.locators if isinstance(chunk.locators, list) else []
    header = ""
    if locators and isinstance(locators[0], dict):
        raw_header = locators[0].get("context_header")
        if isinstance(raw_header, str) and raw_header.strip():
            header = raw_header.strip()
    if not header:
        header = f"[{source.filename}]"
    return f"{header}\n{chunk.content}"


def _resolve_active_generation(
    session: Session,
    knowledge_base_id: str,
    generation: int | None,
) -> int:
    if generation is not None:
        if isinstance(generation, bool) or not isinstance(generation, int) or generation <= 0:
            raise ValueError("generation must be a positive integer")
        return generation
    kb = session.get(KnowledgeBase, knowledge_base_id)
    if kb is not None and kb.active_generation and kb.active_generation >= 1:
        return int(kb.active_generation)
    return 1


def _embed_and_upsert_rows(
    rows: Sequence[tuple[KnowledgeChunk, KnowledgeSource]],
    *,
    embeddings: EmbeddingProvider,
    backend: VectorStore,
    dimension: int,
    embedding_model_id: str,
    active_gen: int,
    auto_create_collection: bool,
    knowledge_base_id: str = "",
    source_id_for_cleanup: str | None = None,
) -> int:
    """Embed rows, validate vectors before mutating Milvus, clean source if needed, and upsert."""
    if not rows:
        return 0

    emb_texts = [_chunk_embedding_text(chunk, source) for chunk, source in rows]
    vectors = embeddings.embed_documents(emb_texts)
    if len(vectors) != len(rows):
        raise KnowledgeVectorError("embedding count does not match chunks")

    validated_vectors: list[list[float]] = []
    for vector in vectors:
        _validate_vector(vector, dimension)
        validated_vectors.append([float(v) for v in vector])

    if auto_create_collection:
        ensure = getattr(backend, "ensure_collection", None)
        if callable(ensure):
            ensure()

    if source_id_for_cleanup is not None:
        delete_fn = getattr(backend, "delete_source_vectors", None)
        if callable(delete_fn):
            delete_fn(knowledge_base_id=knowledge_base_id, source_id=source_id_for_cleanup)

    records = [
        {
            # Include both model and generation in primary key so concurrent
            # generations or embedding models never overwrite each other.
            "id": _vector_record_id(
                knowledge_base_id=source.knowledge_base_id,
                embedding_model_id=embedding_model_id,
                chunk_id=chunk.id,
                generation=active_gen,
            ),
            "knowledge_base_id": source.knowledge_base_id,
            "embedding_model_id": embedding_model_id,
            "generation": active_gen,
            "source_id": source.id,
            "chunk_id": chunk.id,
            "content": chunk.content,
            "content_tokens": tokenize_zh(emb_text),
            "vector": vector,
        }
        for (chunk, source), emb_text, vector in zip(
            rows, emb_texts, validated_vectors, strict=True
        )
    ]
    backend.upsert(records=records)
    return len(records)


def index_source_chunks(
    session: Session,
    *,
    knowledge_base_id: str,
    source_id: str,
    embeddings: EmbeddingProvider,
    backend: VectorStore,
    dimension: int,
    embedding_model_id: str,
    generation: int | None = None,
    auto_create_collection: bool = False,
) -> int:
    """Incrementally embed and upsert leaf/child chunks belonging to one source."""
    _validate_model_id(embedding_model_id)
    _validate_dimension(dimension)
    if not isinstance(knowledge_base_id, str) or not knowledge_base_id.strip():
        raise ValueError("knowledge base is required")
    if not isinstance(source_id, str) or not source_id.strip():
        raise ValueError("source_id is required")

    active_gen = _resolve_active_generation(session, knowledge_base_id, generation)
    rows = list(
        session.execute(
            select(KnowledgeChunk, KnowledgeSource)
            .join(KnowledgeSource, KnowledgeChunk.source_id == KnowledgeSource.id)
            .where(
                KnowledgeSource.id == source_id,
                KnowledgeSource.knowledge_base_id == knowledge_base_id,
                KnowledgeSource.status.in_(("chunked", "indexing", "ready")),
                or_(KnowledgeChunk.chunk_role.is_(None), KnowledgeChunk.chunk_role != "parent"),
            )
            .order_by(KnowledgeChunk.sequence)
        ).all()
    )
    return _embed_and_upsert_rows(
        [(chunk, source) for chunk, source in rows],
        embeddings=embeddings,
        backend=backend,
        dimension=dimension,
        embedding_model_id=embedding_model_id,
        active_gen=active_gen,
        auto_create_collection=auto_create_collection,
        knowledge_base_id=knowledge_base_id,
        source_id_for_cleanup=source_id,
    )


def index_knowledge_base(
    session: Session,
    *,
    knowledge_base_id: str,
    embeddings: EmbeddingProvider,
    backend: VectorStore,
    dimension: int,
    embedding_model_id: str,
    generation: int | None = None,
    auto_create_collection: bool = False,
) -> int:
    """Embed and upsert leaf/child chunks belonging to all ready sources in one KB."""
    _validate_model_id(embedding_model_id)
    _validate_dimension(dimension)
    if not isinstance(knowledge_base_id, str) or not knowledge_base_id.strip():
        raise ValueError("knowledge base is required")

    active_gen = _resolve_active_generation(session, knowledge_base_id, generation)
    rows = list(
        session.execute(
            select(KnowledgeChunk, KnowledgeSource)
            .join(KnowledgeSource, KnowledgeChunk.source_id == KnowledgeSource.id)
            .where(
                KnowledgeSource.knowledge_base_id == knowledge_base_id,
                KnowledgeSource.status == "ready",
                or_(KnowledgeChunk.chunk_role.is_(None), KnowledgeChunk.chunk_role != "parent"),
            )
            .order_by(KnowledgeSource.id, KnowledgeChunk.sequence)
        ).all()
    )
    return _embed_and_upsert_rows(
        [(chunk, source) for chunk, source in rows],
        embeddings=embeddings,
        backend=backend,
        dimension=dimension,
        embedding_model_id=embedding_model_id,
        active_gen=active_gen,
        auto_create_collection=auto_create_collection,
        knowledge_base_id=knowledge_base_id,
    )


def _rrf_merge(
    dense_rows: Sequence[dict],
    sparse_rows: Sequence[dict],
    *,
    rrf_k: int = 60,
) -> list[dict]:
    """Reciprocal Rank Fusion over verified dense and sparse hit dicts."""
    fused: dict[str, dict] = {}
    scores: dict[str, float] = {}
    for rank, row in enumerate(dense_rows, start=1):
        cid = str(row["chunk_id"])
        fused.setdefault(cid, dict(row))
        scores[cid] = scores.get(cid, 0.0) + 1.0 / (rrf_k + rank)
    for rank, row in enumerate(sparse_rows, start=1):
        cid = str(row["chunk_id"])
        fused.setdefault(cid, dict(row))
        scores[cid] = scores.get(cid, 0.0) + 1.0 / (rrf_k + rank)
    ordered = sorted(fused.items(), key=lambda item: scores[item[0]], reverse=True)
    out: list[dict] = []
    for cid, row in ordered:
        merged = dict(row)
        merged["score"] = scores[cid]
        out.append(merged)
    return out


def search_knowledge_base(
    session: Session,
    *,
    knowledge_base_id: str,
    query: str,
    embeddings: EmbeddingProvider,
    backend: VectorStore,
    dimension: int,
    embedding_model_id: str,
    top_k: int = 5,
    settings: Settings | None = None,
    generation: int | None = None,
    expand_parents: bool = False,
) -> list[KnowledgeSearchHit]:
    """Search with mandatory KB/model isolation, provenance validation, optional BM25+rerank."""
    _validate_model_id(embedding_model_id)
    _validate_dimension(dimension)
    if not isinstance(knowledge_base_id, str) or not knowledge_base_id.strip():
        raise ValueError("knowledge base is required")
    if not isinstance(query, str) or not query.strip():
        raise ValueError("query must not be empty")
    if isinstance(top_k, bool) or not isinstance(top_k, int) or not 1 <= top_k <= 100:
        raise ValueError("top_k must be between 1 and 100")

    filters: dict[str, str | int] = {
        "knowledge_base_id": knowledge_base_id,
        "embedding_model_id": embedding_model_id,
    }
    if generation is not None:
        filters["generation"] = generation
    else:
        kb = session.get(KnowledgeBase, knowledge_base_id)
        if kb is not None and kb.active_generation and kb.active_generation >= 1:
            filters["generation"] = int(kb.active_generation)

    sparse_fn = getattr(backend, "sparse_search", None)
    use_hybrid = settings is not None and callable(sparse_fn)
    recall_k = min(100, max(top_k * 3, 15)) if use_hybrid else top_k

    query_vector = embeddings.embed_query(query)
    _validate_vector(query_vector, dimension)
    records = backend.search(
        vector=list(query_vector),
        top_k=recall_k,
        filters=filters,
    )
    if len(records) > recall_k:
        raise KnowledgeVectorError("backend returned too many hits")

    sparse_records: Sequence[dict] = ()
    if use_hybrid and callable(sparse_fn):
        tokens = tokenize_zh(query)
        if tokens:
            try:
                sparse_records = sparse_fn(
                    query_tokens=tokens, top_k=recall_k, filters=filters
                )
            except Exception:
                sparse_records = ()

    def _verify_records(
        raw_records: Sequence[dict],
    ) -> list[tuple[dict, KnowledgeChunk, KnowledgeSource]]:
        verified: list[tuple[dict, KnowledgeChunk, KnowledgeSource]] = []
        seen: set[str] = set()
        for record in raw_records:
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
                    KnowledgeSource.status == "ready",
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
            verified.append((record, chunk, source))
        return verified

    dense_verified = _verify_records(records)
    if sparse_records:
        sparse_verified = _verify_records(sparse_records)
        by_cid: dict[str, tuple[KnowledgeChunk, KnowledgeSource]] = {
            c.id: (c, s) for _, c, s in dense_verified + sparse_verified
        }
        merged_dicts = _rrf_merge(
            [r for r, _, _ in dense_verified],
            [r for r, _, _ in sparse_verified],
            rrf_k=getattr(settings, "retrieval_rrf_k", 60),
        )
    else:
        by_cid = {c.id: (c, s) for _, c, s in dense_verified}
        merged_dicts = [dict(r) for r, _, _ in dense_verified]

    if settings is not None and len(merged_dicts) > 1:
        reranked = rerank_hits(query, merged_dicts, top_k=top_k, settings=settings)
        final_rows = reranked[:top_k]
    else:
        final_rows = merged_dicts[:top_k]

    parent_contents: dict[str, str] = {}
    if expand_parents:
        parent_ids = {
            by_cid[str(r["chunk_id"])][0].parent_id
            for r in final_rows
            if by_cid[str(r["chunk_id"])][0].parent_id
        }
        if parent_ids:
            parent_rows = session.scalars(
                select(KnowledgeChunk).where(KnowledgeChunk.id.in_(parent_ids))
            ).all()
            parent_contents = {p.id: p.content for p in parent_rows}

    hits: list[KnowledgeSearchHit] = []
    for row in final_rows:
        cid = str(row["chunk_id"])
        chunk, source = by_cid[cid]
        raw_score = row.get("rerank_score", row.get("score", 0.0))
        parent_text = parent_contents.get(chunk.parent_id) if chunk.parent_id else None
        hits.append(
            KnowledgeSearchHit(
                chunk=chunk,
                source=source,
                score=float(raw_score),
                parent_content=parent_text,
            )
        )
    return hits


def _vector_record_id(
    *,
    knowledge_base_id: str,
    embedding_model_id: str,
    chunk_id: str,
    generation: int = 1,
) -> str:
    payload = json.dumps(
        [knowledge_base_id, embedding_model_id, generation, chunk_id],
        ensure_ascii=False,
        separators=(",", ":"),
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
