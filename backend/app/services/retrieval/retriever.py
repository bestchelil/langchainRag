"""多知识库隔离混合检索编排器（Phase 3 基座，供 Phase 4 HybridGraphRetriever 复用）。

核心链路：
  多库独立隔离召回（Dense + BM25，强制携带 kb_id + model_id + generation）
    → 批量 SQL 权威回表校验（仅放行 status=="ready" 来源，杜绝幽灵/越权切片）
    → 单库 RRF 融合并保留双路得分与排名
    → 跨库候选汇总与 Reranker 精排（Cross-Encoder / 修复后的词级 MMR）
    → 按 parent_id 去重展开父块 + 字符预算贪心合并
    → 产出标准 EvidenceBundle
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.config import Settings, get_settings
from backend.app.core.ports import EmbeddingProvider, RerankerProvider, VectorStore
from backend.app.services.knowledge_vector import (
    _validate_dimension,
    _validate_model_id,
    _validate_vector,
    rrf_merge_with_details,
    verify_vector_records,
)
from backend.app.services.reranker import build_reranker
from backend.app.services.retrieval.budget import (
    ParentGroup,
    expand_parents,
    merge_with_budget,
)
from backend.app.services.retrieval.models import (
    CitationItem,
    ContextBlock,
    EvidenceBundle,
    EvidenceChunk,
    RetrievalMode,
    RetrievalOptions,
)
from backend.app.services.tokenizer_zh import tokenize_zh
from backend.db.knowledge_models import KnowledgeBase, KnowledgeChunk, KnowledgeSource

logger = logging.getLogger(__name__)


def _safe_int(val: Any, default: int, *, low: int, high: int) -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        return default
    return max(low, min(high, val))


def _annotate_single_path(
    verified_rows: list[tuple[dict, KnowledgeChunk, KnowledgeSource]],
    *,
    path: str,
) -> list[dict[str, Any]]:
    """在单路检索（仅 Dense 或仅 Sparse）下补齐统一的得分与排名结构。"""
    out: list[dict[str, Any]] = []
    for idx, (record, chunk, source) in enumerate(verified_rows, start=1):
        score = float(record["score"])
        item: dict[str, Any] = {
            **record,
            "dense_score": score if path == "dense" else None,
            "dense_rank": idx if path == "dense" else None,
            "sparse_score": score if path == "sparse" else None,
            "sparse_rank": idx if path == "sparse" else None,
            "rrf_score": None,
            "score": score,
            "rank": idx,
            "retrieval_channels": [path],
            "_chunk": chunk,
            "_source": source,
        }
        out.append(item)
    return out


class KnowledgeRetriever:
    """面向 Ports 协议的多知识库混合检索编排器。"""

    def __init__(
        self,
        *,
        session: Session,
        embeddings: EmbeddingProvider,
        vector_store: VectorStore,
        reranker: RerankerProvider | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.session = session
        self.embeddings = embeddings
        self.vector_store = vector_store
        self.reranker = reranker
        self.settings = settings or get_settings()

    def _resolve_params(
        self,
        kbs: Sequence[KnowledgeBase],
        options: RetrievalOptions | None,
    ) -> tuple[int, int, int, int, RetrievalMode, bool, bool | None]:
        opts = options or RetrievalOptions()
        kb_cfg: dict[str, Any] = (
            dict(kbs[0].retrieval_config or {}) if len(kbs) == 1 and kbs[0].retrieval_config else {}
        )

        default_top_k = _safe_int(kb_cfg.get("top_k"), 5, low=1, high=50)
        top_k = _safe_int(opts.top_k, default_top_k, low=1, high=100)

        default_recall_k = _safe_int(
            kb_cfg.get("recall_k"),
            max(int(getattr(self.settings, "retrieval_recall_k", 20)), top_k * 3, 15),
            low=top_k,
            high=100,
        )
        recall_k = _safe_int(opts.recall_k, default_recall_k, low=top_k, high=100)

        default_rrf_k = _safe_int(
            kb_cfg.get("rrf_k"),
            int(getattr(self.settings, "retrieval_rrf_k", 60)),
            low=1,
            high=1000,
        )
        rrf_k = _safe_int(opts.rrf_k, default_rrf_k, low=1, high=1000)

        default_budget = _safe_int(
            kb_cfg.get("budget_chars"),
            int(getattr(self.settings, "retrieval_budget_chars", 4000)),
            low=200,
            high=40000,
        )
        budget_chars = _safe_int(opts.budget_chars, default_budget, low=200, high=40000)

        rerank_enabled = opts.rerank_enabled
        if rerank_enabled is None and isinstance(kb_cfg.get("rerank_enabled"), bool):
            rerank_enabled = bool(kb_cfg["rerank_enabled"])

        return top_k, recall_k, rrf_k, budget_chars, opts.mode, opts.expand_parents, rerank_enabled

    def _load_ordered_kbs(self, unique_kb_ids: Sequence[str]) -> list[KnowledgeBase]:
        kbs_rows = list(
            self.session.scalars(
                select(KnowledgeBase).where(KnowledgeBase.id.in_(unique_kb_ids))
            ).all()
        )
        kb_by_id = {kb.id: kb for kb in kbs_rows}
        return [kb_by_id[kid] for kid in unique_kb_ids if kid in kb_by_id]

    def _recall_rag_candidates(
        self,
        *,
        ordered_kbs: Sequence[KnowledgeBase],
        clean_query: str,
        recall_k: int,
        rrf_k: int,
        mode: RetrievalMode,
    ) -> tuple[list[dict[str, Any]], list[str]]:
        """执行多知识库隔离 Dense + BM25 召回、SQL 权威校验与单库 RRF 融合。"""
        dimension = int(getattr(self.settings, "embedding_dim", 1024))
        embedding_model_id = str(getattr(self.settings, "embedding_model", "") or "").strip()
        _validate_dimension(dimension)
        _validate_model_id(embedding_model_id)

        sparse_fn = getattr(self.vector_store, "sparse_search", None)
        can_sparse = callable(sparse_fn) and mode in ("hybrid", "sparse")
        need_dense = mode in ("hybrid", "dense")

        # 同一问题在多库检索时只计算一次 Query 向量与中文分词，避免重复调用 Embedding。
        query_vector: list[float] | None = None
        if need_dense:
            raw_vec = self.embeddings.embed_query(clean_query)
            _validate_vector(raw_vec, dimension)
            query_vector = [float(v) for v in raw_vec]
        query_tokens = tokenize_zh(clean_query) if can_sparse else ""

        warnings: list[str] = []
        pooled_candidates: list[dict[str, Any]] = []

        for kb in ordered_kbs:
            if kb.embedding_model_id and kb.embedding_model_id != embedding_model_id:
                warnings.append(
                    f"知识库 {kb.name} 使用向量模型 {kb.embedding_model_id}，"
                    f"与当前配置 {embedding_model_id} 不一致，已跳过"
                )
                continue

            active_gen = int(kb.active_generation or 1)
            filters: dict[str, str | int] = {
                "knowledge_base_id": kb.id,
                "embedding_model_id": kb.embedding_model_id or embedding_model_id,
                "generation": active_gen,
            }

            dense_verified: list[tuple[dict, KnowledgeChunk, KnowledgeSource]] = []
            if need_dense and query_vector is not None:
                raw_dense = self.vector_store.search(
                    vector=query_vector,
                    top_k=recall_k,
                    filters=filters,
                )
                dense_verified = verify_vector_records(
                    self.session,
                    raw_dense,
                    knowledge_base_id=kb.id,
                    embedding_model_id=str(filters["embedding_model_id"]),
                )

            sparse_verified: list[tuple[dict, KnowledgeChunk, KnowledgeSource]] = []
            if can_sparse and query_tokens and callable(sparse_fn):
                try:
                    raw_sparse = sparse_fn(
                        query_tokens=query_tokens,
                        top_k=recall_k,
                        filters=filters,
                    )
                    sparse_verified = verify_vector_records(
                        self.session,
                        raw_sparse,
                        knowledge_base_id=kb.id,
                        embedding_model_id=str(filters["embedding_model_id"]),
                    )
                except Exception as exc:
                    logger.warning("KB %s BM25 稀疏检索失败，自动降级为 Dense: %s", kb.id, exc)
                    warnings.append(f"知识库 {kb.name} BM25 检索降级")
                    sparse_verified = []

            if dense_verified and sparse_verified:
                by_cid = {
                    chunk.id: (chunk, source)
                    for _, chunk, source in dense_verified + sparse_verified
                }
                merged = rrf_merge_with_details(
                    [r for r, _, _ in dense_verified],
                    [r for r, _, _ in sparse_verified],
                    rrf_k=rrf_k,
                )
                for row in merged:
                    chunk, source = by_cid[str(row["chunk_id"])]
                    row["_chunk"] = chunk
                    row["_source"] = source
                    channels = []
                    if row.get("dense_rank") is not None:
                        channels.append("dense")
                    if row.get("sparse_rank") is not None:
                        channels.append("sparse")
                    row["retrieval_channels"] = channels
                pooled_candidates.extend(merged)
            elif dense_verified:
                pooled_candidates.extend(_annotate_single_path(dense_verified, path="dense"))
            elif sparse_verified:
                pooled_candidates.extend(_annotate_single_path(sparse_verified, path="sparse"))

        return pooled_candidates, warnings

    def _rerank_to_evidence_chunks(
        self,
        *,
        clean_query: str,
        pooled_candidates: list[dict[str, Any]],
        top_k: int,
        rerank_enabled: bool | None,
    ) -> tuple[list[EvidenceChunk], str]:
        """跨库候选预排序、统一 Reranker 精排，并批量补充直属父块 sequence。"""
        pooled_candidates.sort(
            key=lambda item: float(item.get("rrf_score") or item.get("score") or 0.0),
            reverse=True,
        )
        reranker = self.reranker or build_reranker(
            self.settings, rerank_enabled=rerank_enabled
        )
        if len(pooled_candidates) > 1:
            final_rows = reranker.rerank(
                query=clean_query, hits=pooled_candidates, top_k=top_k
            )
        else:
            only = dict(pooled_candidates[0])
            only.setdefault("rerank_score", float(only.get("score", 0.0)))
            only["rank"] = 1
            final_rows = [only]

        parent_ids = {
            row["_chunk"].parent_id
            for row in final_rows
            if isinstance(row.get("_chunk"), KnowledgeChunk) and row["_chunk"].parent_id
        }
        parent_seq_map: dict[str, int] = {}
        if parent_ids:
            for pid, pseq in self.session.execute(
                select(KnowledgeChunk.id, KnowledgeChunk.sequence).where(
                    KnowledgeChunk.id.in_(parent_ids)
                )
            ).all():
                parent_seq_map[pid] = pseq

        evidence_chunks: list[EvidenceChunk] = []
        for idx, row in enumerate(final_rows, start=1):
            chunk: KnowledgeChunk = row["_chunk"]
            source: KnowledgeSource = row["_source"]
            locators = list(chunk.locators) if isinstance(chunk.locators, list) else []
            raw_score = row.get("rerank_score", row.get("score", 0.0))
            evidence_chunks.append(
                EvidenceChunk(
                    chunk_id=chunk.id,
                    source_id=source.id,
                    knowledge_base_id=source.knowledge_base_id,
                    filename=source.filename,
                    sequence=chunk.sequence,
                    parent_id=chunk.parent_id,
                    parent_sequence=parent_seq_map.get(chunk.parent_id)
                    if chunk.parent_id
                    else None,
                    content=chunk.content,
                    page=chunk.page,
                    block_type=chunk.block_type,
                    locators=locators,
                    dense_score=row.get("dense_score"),
                    dense_rank=row.get("dense_rank"),
                    sparse_score=row.get("sparse_score"),
                    sparse_rank=row.get("sparse_rank"),
                    rrf_score=row.get("rrf_score"),
                    rerank_score=row.get("rerank_score"),
                    score=float(raw_score or 0.0),
                    rank=int(row.get("rank", idx)),
                    retrieval_channels=list(row.get("retrieval_channels") or []),
                    graph_score=row.get("graph_score"),
                )
            )
        return evidence_chunks, type(reranker).__name__

    def _build_parent_groups(
        self,
        evidence_chunks: Sequence[EvidenceChunk],
        *,
        expand_flag: bool,
    ) -> list[ParentGroup]:
        if expand_flag:
            return expand_parents(self.session, evidence_chunks)
        return [
            ParentGroup(
                block=ContextBlock(
                    block_id=ev.chunk_id,
                    parent_id=ev.parent_id,
                    source_id=ev.source_id,
                    knowledge_base_id=ev.knowledge_base_id,
                    filename=ev.filename,
                    sequence=ev.sequence,
                    content=ev.content,
                    truncated=False,
                    hit_child_ids=[ev.chunk_id],
                    hit_child_seqs=[ev.sequence],
                    page=ev.page,
                    block_type=ev.block_type,
                    locators=list(ev.locators),
                    score=ev.score,
                ),
                matching_children=[ev],
            )
            for ev in evidence_chunks
        ]

    @staticmethod
    def _build_citations(
        evidence_chunks: Sequence[EvidenceChunk],
        parent_groups: Sequence[ParentGroup],
    ) -> list[CitationItem]:
        parent_text_by_id: dict[str, str] = {
            g.block.parent_id: g.block.content for g in parent_groups if g.block.parent_id
        }
        return [
            CitationItem(
                index=idx,
                chunk_id=ev.chunk_id,
                source_id=ev.source_id,
                knowledge_base_id=ev.knowledge_base_id,
                filename=ev.filename,
                page=ev.page,
                sequence=ev.sequence,
                content=ev.content,
                parent_content=parent_text_by_id.get(ev.parent_id) if ev.parent_id else None,
                score=ev.score,
                dense_score=ev.dense_score,
                sparse_score=ev.sparse_score,
                rrf_score=ev.rrf_score,
                rerank_score=ev.rerank_score,
                locators=ev.locators,
                retrieval_channels=ev.retrieval_channels,
                graph_score=ev.graph_score,
            )
            for idx, ev in enumerate(evidence_chunks, start=1)
        ]

    def retrieve(
        self,
        *,
        query: str,
        knowledge_base_ids: Sequence[str],
        options: RetrievalOptions | None = None,
    ) -> EvidenceBundle:
        """执行单库或多库混合检索，返回可直接供问答与引用展示消费的 EvidenceBundle。"""
        clean_query = query.strip()
        unique_kb_ids = list(
            dict.fromkeys(kid for kid in knowledge_base_ids if kid and kid.strip())
        )
        if not clean_query or not unique_kb_ids:
            budget = (options.budget_chars if options and options.budget_chars else None) or int(
                getattr(self.settings, "retrieval_budget_chars", 4000)
            )
            return EvidenceBundle(
                query=clean_query,
                knowledge_base_ids=unique_kb_ids,
                budget_chars=budget,
                retrieval_meta={"mode": options.mode if options else "hybrid", "empty_input": True},
            )

        ordered_kbs = self._load_ordered_kbs(unique_kb_ids)
        top_k, recall_k, rrf_k, budget_chars, mode, expand_flag, rerank_enabled = (
            self._resolve_params(ordered_kbs, options)
        )
        if not ordered_kbs:
            return EvidenceBundle(
                query=clean_query,
                knowledge_base_ids=unique_kb_ids,
                budget_chars=budget_chars,
                retrieval_meta={"mode": mode, "warnings": ["未找到可用知识库"]},
            )

        pooled_candidates, warnings = self._recall_rag_candidates(
            ordered_kbs=ordered_kbs,
            clean_query=clean_query,
            recall_k=recall_k,
            rrf_k=rrf_k,
            mode=mode,
        )

        if not pooled_candidates:
            return EvidenceBundle(
                query=clean_query,
                knowledge_base_ids=[kb.id for kb in ordered_kbs],
                budget_chars=budget_chars,
                retrieval_meta={
                    "mode": mode,
                    "candidate_count": 0,
                    "warnings": warnings,
                },
            )

        evidence_chunks, reranker_name = self._rerank_to_evidence_chunks(
            clean_query=clean_query,
            pooled_candidates=pooled_candidates,
            top_k=top_k,
            rerank_enabled=rerank_enabled,
        )
        parent_groups = self._build_parent_groups(evidence_chunks, expand_flag=expand_flag)
        context_blocks, context_chars = merge_with_budget(
            parent_groups, budget_chars=budget_chars
        )
        citations = self._build_citations(evidence_chunks, parent_groups)

        return EvidenceBundle(
            query=clean_query,
            knowledge_base_ids=[kb.id for kb in ordered_kbs],
            evidence_chunks=evidence_chunks,
            context_blocks=context_blocks,
            citations=citations,
            context_chars=context_chars,
            budget_chars=budget_chars,
            retrieval_meta={
                "mode": mode,
                "kb_count": len(ordered_kbs),
                "candidate_count": len(pooled_candidates),
                "hit_count": len(evidence_chunks),
                "context_block_count": len(context_blocks),
                "reranker": reranker_name,
                "warnings": warnings,
            },
        )
