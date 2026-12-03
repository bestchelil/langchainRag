"""小样本闭环验证方案B：视觉描述入索引后，figure 检索命中是否提升。

对 enrichment.json 里每个 figure 的视觉描述文本作为查询，dense+sparse→RRF 检索，
rank_by_atom 找该 figure 原子（canonical 或 ai_description 子块）的名次。

跑两次对比：
  before: 默认 live 索引（figure 只有 caption 文字）
  after:  隔离索引（DATABASE_URL/MILVUS_COLLECTION 指向视觉描述重建的库）
"""
import argparse
import json
from pathlib import Path

from backend.app.config import get_settings
from backend.app.services import embedding_factory, retrieval_service as retrieval
from backend.app.services.tokenizer_zh import tokenize_zh
from backend.app.services.vector_store import dense_search, sparse_search
from backend.db.session import get_session_factory
from backend.scripts.eval_enrichment import rank_by_atom


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--enrichment', type=Path, required=True)
    ap.add_argument('--output', type=Path, required=True)
    ap.add_argument('--topk', type=int, default=10)
    args = ap.parse_args()

    settings = get_settings()
    data = json.loads(args.enrichment.read_text(encoding='utf-8'))
    descriptions = data['descriptions']
    model = embedding_factory.create_embedding(settings)
    depth = settings.retrieval_recall_k

    rows = []
    with get_session_factory()() as session:
        for atom_id, item in descriptions.items():
            query = item['text']
            vector = model.embed_query(query)
            tokens = tokenize_zh(query)
            dense = dense_search(vector, depth, settings=settings)
            sparse = sparse_search(tokens, depth, settings=settings)
            fused = retrieval.rrf_fuse(dense, sparse, k=settings.retrieval_rrf_k)
            retrieval._backfill_child_source(session, fused)
            rank, is_desc = rank_by_atom(fused, atom_id)
            rows.append({'atom_id': atom_id, 'query': query, 'rank': rank,
                         'hit_is_description': is_desc})
            print(f"[{rank if rank else 'miss':>4}] {query[:40]}", flush=True)

    summary = {
        'collection': settings.milvus_collection,
        'total': len(rows),
        'hit5': sum(bool(r['rank'] and r['rank'] <= 5) for r in rows),
        'hit10': sum(bool(r['rank'] and r['rank'] <= args.topk) for r in rows),
        'hit_via_description': sum(bool(r['hit_is_description']) for r in rows),
        'avg_rank': round(sum(r['rank'] or (depth + 1) for r in rows) / len(rows), 2),
    }
    args.output.write_text(json.dumps({'summary': summary, 'rows': rows}, ensure_ascii=False, indent=2), encoding='utf-8')
    print('SUMMARY', json.dumps(summary, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
