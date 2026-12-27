"""RAG 检索质量量化评测脚本（支持离线确定性回归与线上真实知识库评测）。

指标说明：
- HitRate@K：Top-K 中是否至少命中 1 条相关片段
- Recall@K ：Top-K 命中的相关片段占全部标注相关片段的比例
- MRR      ：首个相关片段倒数排名的均值（越接近 1 越靠前）
- NDCG@K   ：考虑排序位置增益的归一化折损累计增益

用法：
  # 1. 离线合成评测（无需 MySQL/Milvus/API Key，验证 BM25/RRF/MMR 编排链路）
  uv run python -m eval.run_eval --top-k 3

  # 2. 线上真实知识库评测（需配置 backend/.env 且知识库已就绪）
  uv run python -m eval.run_eval --live --kb-id <KB_ID> --dataset eval/my_golden.json --top-k 5
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from backend.app.services.knowledge_vector import rrf_merge_with_details
from backend.app.services.reranker import mmr_rerank
from backend.app.services.tokenizer_zh import tokenize_zh

DEFAULT_DATASET = Path(__file__).with_name("sample_dataset.json")


def compute_metrics(
    ranked_ids: Sequence[str],
    relevant_ids: Sequence[str],
    *,
    top_k: int,
) -> dict[str, float]:
    """计算单条查询的 HitRate@K、Recall@K、MRR 与 NDCG@K。"""
    rel_set = set(relevant_ids)
    if not rel_set or top_k <= 0:
        return {"hit_rate": 0.0, "recall": 0.0, "mrr": 0.0, "ndcg": 0.0}

    top = list(ranked_ids[:top_k])
    hits = [1 if cid in rel_set else 0 for cid in top]
    hit_rate = 1.0 if any(hits) else 0.0
    recall = sum(hits) / len(rel_set)

    mrr = 0.0
    for rank, flag in enumerate(hits, start=1):
        if flag:
            mrr = 1.0 / rank
            break

    dcg = sum(flag / math.log2(rank + 1) for rank, flag in enumerate(hits, start=1))
    ideal_hits = [1] * min(len(rel_set), top_k)
    idcg = sum(flag / math.log2(rank + 1) for rank, flag in enumerate(ideal_hits, start=1))
    ndcg = (dcg / idcg) if idcg > 0 else 0.0
    return {"hit_rate": hit_rate, "recall": recall, "mrr": mrr, "ndcg": ndcg}


def _aggregate_metrics(rows: Sequence[Mapping[str, float]]) -> dict[str, float]:
    if not rows:
        return {"hit_rate": 0.0, "recall": 0.0, "mrr": 0.0, "ndcg": 0.0}
    n = len(rows)
    return {
        k: round(sum(r[k] for r in rows) / n, 4)
        for k in ("hit_rate", "recall", "mrr", "ndcg")
    }


def _bm25_scores(
    query: str,
    chunks: Sequence[Mapping[str, Any]],
    *,
    k1: float = 1.5,
    b: float = 0.75,
) -> list[dict[str, Any]]:
    """使用项目真实的 tokenize_zh() 计算标准 BM25 字面召回排序。"""
    q_tokens = tokenize_zh(query).split()
    doc_tokens = [tokenize_zh(str(c["content"])).split() for c in chunks]
    n_docs = len(chunks)
    if not q_tokens or n_docs == 0:
        return []
    avgdl = sum(len(dt) for dt in doc_tokens) / max(1, n_docs)
    df: Counter[str] = Counter()
    for dt in doc_tokens:
        for tok in set(dt):
            df[tok] += 1

    scored: list[dict[str, Any]] = []
    for chunk, dt in zip(chunks, doc_tokens, strict=True):
        tf = Counter(dt)
        dl = len(dt)
        score = 0.0
        for tok in q_tokens:
            if tf[tok] == 0:
                continue
            idf = math.log((n_docs - df[tok] + 0.5) / (df[tok] + 0.5) + 1.0)
            denom = tf[tok] + k1 * (1.0 - b + b * dl / max(1.0, avgdl))
            score += idf * (tf[tok] * (k1 + 1.0)) / denom
        if score > 0.0:
            scored.append(
                {
                    "chunk_id": chunk["id"],
                    "source_id": chunk.get("source", ""),
                    "content": chunk["content"],
                    "score": score,
                }
            )
    scored.sort(key=lambda r: r["score"], reverse=True)
    return scored


def _concept_cosine_scores(
    query_concepts: Sequence[str],
    chunks: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """离线语义向量相似度替身（基于标注概念集合的余弦相似度，不含字面匹配）。"""
    q_set = set(query_concepts)
    if not q_set:
        return []
    scored: list[dict[str, Any]] = []
    for chunk in chunks:
        c_set = set(chunk.get("concepts") or ())
        if not c_set:
            continue
        inter = len(q_set & c_set)
        if inter == 0:
            continue
        score = inter / math.sqrt(len(q_set) * len(c_set))
        scored.append(
            {
                "chunk_id": chunk["id"],
                "source_id": chunk.get("source", ""),
                "content": chunk["content"],
                "score": score,
            }
        )
    scored.sort(key=lambda r: r["score"], reverse=True)
    return scored


def run_offline_eval(
    dataset: Mapping[str, Any],
    *,
    top_k: int = 3,
    rrf_k: int = 60,
    mmr_lambda: float = 0.7,
) -> dict[str, dict[str, float]]:
    """在离线样例集上对比 dense_only / sparse_only / hybrid_rrf / hybrid_rrf_mmr。"""
    chunks = list(dataset["chunks"])
    queries = list(dataset["queries"])
    buckets: dict[str, list[dict[str, float]]] = {
        "dense_only": [],
        "sparse_only": [],
        "hybrid_rrf": [],
        "hybrid_rrf_mmr": [],
    }
    for q in queries:
        question = str(q["question"])
        rel_ids = list(q["relevant_ids"])
        dense = _concept_cosine_scores(list(q.get("concepts") or ()), chunks)
        sparse = _bm25_scores(question, chunks)
        hybrid = rrf_merge_with_details(dense, sparse, rrf_k=rrf_k)
        mmr = mmr_rerank(hybrid, top_k=top_k, lambda_mult=mmr_lambda)

        buckets["dense_only"].append(
            compute_metrics([r["chunk_id"] for r in dense], rel_ids, top_k=top_k)
        )
        buckets["sparse_only"].append(
            compute_metrics([r["chunk_id"] for r in sparse], rel_ids, top_k=top_k)
        )
        buckets["hybrid_rrf"].append(
            compute_metrics([r["chunk_id"] for r in hybrid], rel_ids, top_k=top_k)
        )
        buckets["hybrid_rrf_mmr"].append(
            compute_metrics([r["chunk_id"] for r in mmr], rel_ids, top_k=top_k)
        )

    return {name: _aggregate_metrics(rows) for name, rows in buckets.items()}


def run_live_eval(
    dataset: Mapping[str, Any],
    *,
    kb_id: str,
    top_k: int = 5,
) -> dict[str, dict[str, float]]:
    """连接真实 MySQL + Milvus + Embedding 服务评测指定知识库。"""
    from backend.app.config import get_settings
    from backend.app.services.kb_pipeline import build_kb_embeddings, build_kb_vector_backend
    from backend.app.services.retrieval import KnowledgeRetriever, RetrievalOptions
    from backend.db.session import get_session_factory

    settings = get_settings()
    queries = list(dataset["queries"])
    buckets: dict[str, list[dict[str, float]]] = {
        "dense": [],
        "sparse": [],
        "hybrid": [],
    }
    with get_session_factory()() as session:
        retriever = KnowledgeRetriever(
            session=session,
            embeddings=build_kb_embeddings(settings),
            vector_store=build_kb_vector_backend(settings),
            settings=settings,
        )
        for q in queries:
            rel_ids = list(q["relevant_ids"])
            for mode in ("dense", "sparse", "hybrid"):
                bundle = retriever.retrieve(
                    query=str(q["question"]),
                    knowledge_base_ids=[kb_id],
                    options=RetrievalOptions(mode=mode, top_k=top_k),
                )
                ranked = [c.chunk_id for c in bundle.evidence_chunks]
                buckets[mode].append(compute_metrics(ranked, rel_ids, top_k=top_k))
    return {name: _aggregate_metrics(rows) for name, rows in buckets.items()}


def format_markdown_table(results: Mapping[str, Mapping[str, float]], *, top_k: int) -> str:
    lines = [
        f"| 策略 | HitRate@{top_k} | Recall@{top_k} | MRR | NDCG@{top_k} |",
        "| --- | --- | --- | --- | --- |",
    ]
    for name, m in results.items():
        lines.append(
            f"| `{name}` | {m['hit_rate']:.4f} | {m['recall']:.4f} "
            f"| {m['mrr']:.4f} | {m['ndcg']:.4f} |"
        )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="langchainRag 检索质量量化评测")
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--top-k", type=int, default=3)
    parser.add_argument("--live", action="store_true", help="连接真实知识库执行线上评测")
    parser.add_argument("--kb-id", type=str, default="", help="线上评测目标知识库 ID")
    parser.add_argument("--output", type=Path, default=None, help="可选：保存 JSON 报告路径")
    args = parser.parse_args(argv)

    dataset = json.loads(args.dataset.read_text(encoding="utf-8"))
    if args.live:
        if not args.kb_id.strip():
            parser.error("--live 模式必须指定 --kb-id")
        results = run_live_eval(dataset, kb_id=args.kb_id.strip(), top_k=args.top_k)
        mode_label = f"线上评测 (kb={args.kb_id.strip()})"
    else:
        results = run_offline_eval(dataset, top_k=args.top_k)
        mode_label = "离线评测 (合成概念余弦向量 + 真实 tokenize_zh/BM25/RRF/MMR)"

    print(f"# RAG 检索质量评测 — {mode_label}\n")
    print(format_markdown_table(results, top_k=args.top_k))
    if args.output is not None:
        args.output.write_text(
            json.dumps({"mode": mode_label, "top_k": args.top_k, "metrics": results}, indent=2),
            encoding="utf-8",
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
