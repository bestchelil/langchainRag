"""Multi-Query 扩充 + 融合评测（full_gold.json needle 级，42 正例）。

对比：基线单路 RRF（原 query dense+sparse）vs Multi-Query 扩充融合
（原 query 权重 1.0 + K 个改写查询权重 w，每路 dense+sparse → 加权 RRF）。

复用 eval_multi_recall 的 needle 匹配（matching_ids/rank）与 eval_multi_query 的
改写生成（expand_multi）与加权融合（rrf_fuse_weighted）。
"""
import argparse
import json
from collections import defaultdict
from pathlib import Path

from sqlalchemy import select

from backend.app.config import get_settings
from backend.app.services import embedding_factory, retrieval_service as retrieval
from backend.app.services.tokenizer_zh import tokenize_zh
from backend.app.services.vector_store import dense_search, sparse_search
from backend.db.models import ChunkRole, DocumentChunk, DocumentStatus, TechnicalDocument
from backend.db.session import get_session_factory
from backend.scripts.eval_multi_query import expand_multi, rrf_fuse_weighted
from backend.scripts.eval_multi_recall import matching_ids, rank


def _hit(row, key, k):
    return bool(row.get(key) and row[key] <= k)


def _mrr(rows, key):
    if not rows:
        return 0.0
    return round(sum(1 / r[key] for r in rows if r.get(key) and r[key] <= 10) / len(rows), 4)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--gold", type=Path, required=True)
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--k", type=int, default=3, help="每题的改写查询数")
    ap.add_argument("--weight", type=float, default=0.5, help="改写查询的融合权重")
    ap.add_argument("--batch-size", type=int, default=3, help="改写生成的批大小（推理模型批量爆炸会吞 max_tokens）")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 个正例（smoke）")
    args = ap.parse_args()

    questions = json.loads(args.gold.read_text(encoding="utf-8"))
    positive = [q for q in questions if q["evidence"]]
    if args.limit:
        positive = positive[: args.limit]

    settings = get_settings()
    model = embedding_factory.create_embedding(settings)
    depth = settings.retrieval_recall_k

    # 批量生成改写查询（只对正例）。
    expansions = expand_multi(
        [q["question"] for q in positive], args.k, settings, batch_size=args.batch_size
    )

    rows = []
    with get_session_factory()() as session:
        documents = list(session.scalars(select(TechnicalDocument).where(
            TechnicalDocument.deleted_at.is_(None), TechnicalDocument.status == DocumentStatus.ready)))
        names = {d.id: d.filename for d in documents}
        rows_by_filename = defaultdict(list)
        for child in session.scalars(select(DocumentChunk).where(
                DocumentChunk.document_id.in_(names), DocumentChunk.chunk_role == ChunkRole.child)):
            rows_by_filename[names[child.document_id]].append(child)

        for item, ex in zip(positive, expansions):
            q = item["question"]
            gold_ids = matching_ids(item["evidence"], rows_by_filename)
            if not gold_ids:
                rows.append({**item, "sql_covered": False,
                             "base_rank": None, "multi_rank": None, "rewrites": ex})
                print(len(rows), item["group"], "gold not in SQL", flush=True)
                session.rollback()
                continue

            # 基线：原 query 单路 dense+sparse → rrf。
            dense0 = dense_search(model.embed_query(q), depth, settings=settings)
            sparse0 = sparse_search(tokenize_zh(q), depth, settings=settings)
            base_fused = retrieval.rrf_fuse(dense0, sparse0, k=settings.retrieval_rrf_k)
            retrieval._backfill_child_source(session, base_fused)
            base_rank = rank(base_fused, gold_ids)

            # Multi-Query：原 query(权重 1.0) + K 改写(权重 w) 每路 dense+sparse → 加权 rrf。
            paths = [(dense0, sparse0, 1.0)]
            for rw in ex:
                d = dense_search(model.embed_query(rw), depth, settings=settings)
                s = sparse_search(tokenize_zh(rw), depth, settings=settings)
                paths.append((d, s, args.weight))
            multi_fused = rrf_fuse_weighted(paths, base_k=settings.retrieval_rrf_k)
            retrieval._backfill_child_source(session, multi_fused)
            multi_rank = rank(multi_fused, gold_ids)

            rows.append({**item, "sql_covered": True, "base_rank": base_rank,
                         "multi_rank": multi_rank, "rewrites": ex})
            print(len(rows), item["group"], f"base={base_rank} multi={multi_rank} k={len(ex)}", flush=True)
            session.rollback()

    covered = [r for r in rows if r.get("sql_covered")]
    summary = {
        "positives": len(rows),
        "sql_covered": len(covered),
        "metric": "hit@k / mrr 分母 = positives（含 gold-not-in-SQL 的 miss），与 full_recall_live.json 口径一致",
        "baseline": {f"hit@{kk}": sum(_hit(r, "base_rank", kk) for r in rows) for kk in (1, 3, 5, 10, 20)},
        "multi": {f"hit@{kk}": sum(_hit(r, "multi_rank", kk) for r in rows) for kk in (1, 3, 5, 10, 20)},
        "baseline_mrr10": _mrr(rows, "base_rank"),
        "multi_mrr10": _mrr(rows, "multi_rank"),
    }
    report = {
        "collection": settings.milvus_collection,
        "database_url": settings.database_url,
        "metric": "基线单路 RRF hit@k vs Multi-Query 扩充融合（原 query 权重1.0 + K 改写权重 w）hit@k",
        "results": rows,
        "summary": summary,
    }
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
