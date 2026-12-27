"""RAG + Graph 融合检索编排器（Phase 4 HybridGraphRetriever）。

核心机制：
1. RAG 支路：执行多知识库隔离的 Dense + BM25 召回、批量 SQL 校验与单库 RRF 融合；
2. Graph 支路：对开启图谱的 KB 抽取查询实体、调用 GraphStore.search_subgraph 执行 k-hop BFS，
   通过索引证据表回捞对应原切片并执行权威 SQL 校验；
3. 联合精排：将 RAG 候选与 Graph 回捞切片合并去重后统一送入 Reranker 精排；
4. 双轨预算：按 75%-80% 原文父块 + 20%-25% 图谱摘要切分预算，且图谱未用满的字符自动反哺原文。
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.config import Settings
from backend.app.core.ports import (
    EmbeddingProvider,
    GraphStore,
    LLMProvider,
    RerankerProvider,
    VectorStore,
)
from backend.app.services.graph_rag import extract_query_entities, get_graph_store
from backend.app.services.retrieval.budget import (
    allocate_dual_track_budget,
    build_graph_summary,
    merge_with_budget,
)
from backend.app.services.retrieval.models import (
    EvidenceBundle,
    RetrievalOptions,
)
from backend.app.services.retrieval.retriever import KnowledgeRetriever, _safe_int
from backend.db.knowledge_models import KnowledgeBase, KnowledgeChunk, KnowledgeSource

logger = logging.getLogger(__name__)


class HybridGraphRetriever(KnowledgeRetriever):
    """继承并扩展 KnowledgeRetriever，接入 GraphStore 实现 RAG + Graph 融合检索。"""

    def __init__(
        self,
        *,
        session: Session,
        embeddings: EmbeddingProvider,
        vector_store: VectorStore,
        graph_store: GraphStore | None = None,
        reranker: RerankerProvider | None = None,
        settings: Settings | None = None,
        entity_llm: LLMProvider | None = None,
    ) -> None:
        super().__init__(
            session=session,
            embeddings=embeddings,
            vector_store=vector_store,
            reranker=reranker,
            settings=settings,
        )
        self.graph_store: GraphStore = graph_store or get_graph_store(session, self.settings)
        self.entity_llm = entity_llm

    def _is_graph_enabled(
        self,
        kb: KnowledgeBase,
        options: RetrievalOptions | None,
    ) -> tuple[bool, int]:
        cfg = dict(kb.retrieval_config or {})
        if options is not None and options.graph_enabled is not None:
            enabled = bool(options.graph_enabled)
        elif "graph_enabled" in cfg:
            enabled = bool(cfg["graph_enabled"])
        else:
            enabled = bool(getattr(self.settings, "kb_default_graph_enabled", False))

        default_hops = _safe_int(cfg.get("graph_hops"), 2, low=1, high=3)
        hops = (
            _safe_int(options.graph_hops, default_hops, low=1, high=3)
            if options is not None and options.graph_hops is not None
            else default_hops
        )
        return enabled, hops

    def _verify_graph_chunks(
        self,
        *,
        knowledge_base_id: str,
        chunk_ids: Sequence[str],
    ) -> list[tuple[KnowledgeChunk, KnowledgeSource]]:
        """对图谱子图回捞的 chunk_id 执行权威 SQL 校验（仅放行同库 ready 来源）。"""
        unique_ids = list(dict.fromkeys(cid for cid in chunk_ids if cid))
        if not unique_ids:
            return []
        rows = self.session.execute(
            select(KnowledgeChunk, KnowledgeSource)
            .join(KnowledgeSource, KnowledgeChunk.source_id == KnowledgeSource.id)
            .where(
                KnowledgeChunk.id.in_(unique_ids),
                KnowledgeSource.knowledge_base_id == knowledge_base_id,
                KnowledgeSource.status == "ready",
            )
        ).all()
        by_id = {chunk.id: (chunk, source) for chunk, source in rows}
        verified: list[tuple[KnowledgeChunk, KnowledgeSource]] = []
        for cid in unique_ids:
            match = by_id.get(cid)
            if match is None:
                continue
            chunk, source = match
            if chunk.chunk_role == "parent":
                # 若极少数历史数据误关联到父块，优先取其首条子块送入重排池
                first_child = self.session.scalar(
                    select(KnowledgeChunk)
                    .where(
                        KnowledgeChunk.parent_id == chunk.id,
                        KnowledgeChunk.source_id == source.id,
                    )
                    .order_by(KnowledgeChunk.sequence)
                    .limit(1)
                )
                if first_child is not None:
                    verified.append((first_child, source))
                continue
            verified.append((chunk, source))
        return verified

    def retrieve(
        self,
        *,
        query: str,
        knowledge_base_ids: Sequence[str],
        options: RetrievalOptions | None = None,
    ) -> EvidenceBundle:
        """执行 RAG + Graph 联合召回、统一 Rerank 及双轨预算上下文组装。"""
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

        # 1) RAG 支路：Dense + BM25 + RRF
        pooled_candidates, warnings = self._recall_rag_candidates(
            ordered_kbs=ordered_kbs,
            clean_query=clean_query,
            recall_k=recall_k,
            rrf_k=rrf_k,
            mode=mode,
        )
        by_chunk_id: dict[str, dict[str, Any]] = {
            str(row["chunk_id"]): row for row in pooled_candidates
        }

        # 2) Graph 支路：针对开启 Graph 的 KB 执行 k-hop 子图查询并回捞证据切片
        graph_enabled_kbs: list[str] = []
        for kb in ordered_kbs:
            enabled, _ = self._is_graph_enabled(kb, options)
            if enabled:
                graph_enabled_kbs.append(kb.id)

        all_triples: list[dict[str, Any]] = []
        graph_hit_count = 0
        if graph_enabled_kbs:
            invoke_fn = (
                (lambda p: self.entity_llm.generate([{"role": "user", "content": p}]))
                if self.entity_llm is not None
                else None
            )
            query_terms = extract_query_entities(clean_query, invoke_fn=invoke_fn)

            for kb in ordered_kbs:
                enabled, hops = self._is_graph_enabled(kb, options)
                if not enabled or not query_terms:
                    continue
                try:
                    sub = self.graph_store.search_subgraph(
                        knowledge_base_id=kb.id,
                        query_terms=query_terms,
                        hops=hops,
                        limit=20,
                        max_relations=50,
                        max_source_chunks=recall_k,
                    )
                except Exception as exc:
                    logger.warning("KB %s 图谱子图检索失败，跳过图谱支路: %s", kb.id, exc)
                    warnings.append(f"知识库 {kb.name} 图谱检索降级")
                    continue

                triples = list(sub.get("triples") or [])
                all_triples.extend(triples)

                verified_graph_rows = self._verify_graph_chunks(
                    knowledge_base_id=kb.id,
                    chunk_ids=list(sub.get("chunk_ids") or []),
                )
                for g_rank, (chunk, source) in enumerate(verified_graph_rows, start=1):
                    g_score = 1.0 / (rrf_k + g_rank)
                    existing = by_chunk_id.get(chunk.id)
                    if existing is not None:
                        channels = list(existing.get("retrieval_channels") or [])
                        if "graph" not in channels:
                            channels.append("graph")
                        existing["retrieval_channels"] = channels
                        existing["graph_score"] = max(
                            float(existing.get("graph_score") or 0.0), g_score
                        )
                        # 双路共现证据在 RRF 预排时获得图谱支路加权
                        base_rrf = float(existing.get("rrf_score") or existing.get("score") or 0.0)
                        if existing.get("rrf_score") is not None:
                            existing["rrf_score"] = base_rrf + g_score
                        existing["score"] = base_rrf + g_score
                    else:
                        new_row: dict[str, Any] = {
                            "chunk_id": chunk.id,
                            "source_id": source.id,
                            "knowledge_base_id": source.knowledge_base_id,
                            "content": chunk.content,
                            "dense_score": None,
                            "dense_rank": None,
                            "sparse_score": None,
                            "sparse_rank": None,
                            "rrf_score": None,
                            "graph_score": g_score,
                            "score": g_score,
                            "rank": g_rank,
                            "retrieval_channels": ["graph"],
                            "_chunk": chunk,
                            "_source": source,
                        }
                        pooled_candidates.append(new_row)
                        by_chunk_id[chunk.id] = new_row
                    graph_hit_count += 1

        if not pooled_candidates and not all_triples:
            return EvidenceBundle(
                query=clean_query,
                knowledge_base_ids=[kb.id for kb in ordered_kbs],
                budget_chars=budget_chars,
                retrieval_meta={
                    "mode": mode,
                    "candidate_count": 0,
                    "graph_enabled_kbs": graph_enabled_kbs,
                    "graph_hit_count": 0,
                    "warnings": warnings,
                },
            )

        # 3) 双轨预算分配（先按 22% 配额构造紧凑图谱摘要，未使用余量自动反哺原文父块）
        ratio = (
            float(options.graph_budget_ratio)
            if options is not None and options.graph_budget_ratio is not None
            else 0.22
        )
        _, graph_quota = allocate_dual_track_budget(
            total_budget_chars=budget_chars,
            has_graph=bool(all_triples),
            graph_budget_ratio=ratio,
        )
        graph_summary, selected_triples, graph_used_chars = build_graph_summary(
            all_triples, max_chars=graph_quota
        )
        effective_text_budget = max(0, budget_chars - graph_used_chars)

        # 4) 统一精排 + 父块展开 + 原文轨贪心合并
        if pooled_candidates:
            evidence_chunks, reranker_name = self._rerank_to_evidence_chunks(
                clean_query=clean_query,
                pooled_candidates=pooled_candidates,
                top_k=top_k,
                rerank_enabled=rerank_enabled,
            )
            parent_groups = self._build_parent_groups(
                evidence_chunks, expand_flag=expand_flag
            )
            context_blocks, text_used_chars = merge_with_budget(
                parent_groups, budget_chars=effective_text_budget
            )
            citations = self._build_citations(evidence_chunks, parent_groups)
        else:
            evidence_chunks = []
            reranker_name = "none"
            context_blocks = []
            text_used_chars = 0
            citations = []

        return EvidenceBundle(
            query=clean_query,
            knowledge_base_ids=[kb.id for kb in ordered_kbs],
            evidence_chunks=evidence_chunks,
            context_blocks=context_blocks,
            citations=citations,
            context_chars=text_used_chars,
            budget_chars=budget_chars,
            graph_triples=selected_triples,
            graph_summary=graph_summary,
            retrieval_meta={
                "mode": mode,
                "kb_count": len(ordered_kbs),
                "candidate_count": len(pooled_candidates),
                "hit_count": len(evidence_chunks),
                "context_block_count": len(context_blocks),
                "reranker": reranker_name,
                "graph_enabled_kbs": graph_enabled_kbs,
                "graph_hit_count": graph_hit_count,
                "graph_triple_count": len(selected_triples),
                "budget_allocation": {
                    "total_budget_chars": budget_chars,
                    "graph_quota_chars": graph_quota,
                    "graph_used_chars": graph_used_chars,
                    "text_budget_chars": effective_text_budget,
                    "text_used_chars": text_used_chars,
                    "total_used_chars": text_used_chars + graph_used_chars,
                },
                "warnings": warnings,
            },
        )
