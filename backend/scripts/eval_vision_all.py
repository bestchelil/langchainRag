"""全量视觉描述入索引后的检索命中汇总（9 文档）。

复用 eval_vision 的核心逻辑（视觉描述作 query → dense+sparse → RRF → rank_by_atom），
一次初始化 embedding/session，串行遍历所有文档的 enrichment.json，输出每文档 + 总 summary。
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

DOCS = [
    ("hardware", "pdf_analysis/acceptance/enrichment_vision_hardware.json"),
    ("arduino", "pdf_analysis/acceptance/enrichment_vision_arduino.json"),
    ("idf", "pdf_analysis/acceptance/enrichment_vision_idf.json"),
    ("micropython", "pdf_analysis/acceptance/enrichment_vision_micropython.json"),
    ("readme", "pdf_analysis/acceptance/enrichment_vision_readme.json"),
    ("ide", "pdf_analysis/acceptance/enrichment_vision_ide.json"),
    ("freertos", "pdf_analysis/acceptance/enrichment_vision_freertos.json"),
    ("tutorial", "pdf_analysis/acceptance/enrichment_vision_tutorial.json"),
    ("lvgl", "pdf_analysis/acceptance/enrichment_vision_full.json"),
]


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--output', type=Path, required=True)
    ap.add_argument('--topk', type=int, default=10)
    args = ap.parse_args()

    settings = get_settings()
    model = embedding_factory.create_embedding(settings)
    depth = settings.retrieval_recall_k

    per_doc = []
    totals = dict(total=0, hit5=0, hit10=0, desc=0, rank_sum=0.0)
    with get_session_factory()() as session:
        for name, path in DOCS:
            p = Path(path)
            if not p.exists():
                print(f"[{name}] 跳过（{p} 不存在）", flush=True)
                continue
            data = json.loads(p.read_text(encoding='utf-8'))
            descriptions = data['descriptions']
            hit5 = hit10 = desc = 0
            ranks = []
            for atom_id, item in descriptions.items():
                query = item['text']
                vector = model.embed_query(query)
                tokens = tokenize_zh(query)
                dense = dense_search(vector, depth, settings=settings)
                sparse = sparse_search(tokens, depth, settings=settings)
                fused = retrieval.rrf_fuse(dense, sparse, k=settings.retrieval_rrf_k)
                retrieval._backfill_child_source(session, fused)
                rank, is_desc = rank_by_atom(fused, atom_id)
                ranks.append(rank or (depth + 1))
                if rank and rank <= 5:
                    hit5 += 1
                if rank and rank <= args.topk:
                    hit10 += 1
                if is_desc:
                    desc += 1
            n = len(descriptions)
            avg = round(sum(ranks) / n, 2)
            per_doc.append({'doc': name, 'total': n, 'hit5': hit5,
                            'hit10': hit10, 'hit_via_description': desc,
                            'avg_rank': avg})
            totals['total'] += n
            totals['hit5'] += hit5
            totals['hit10'] += hit10
            totals['desc'] += desc
            totals['rank_sum'] += sum(ranks)
            print(f"[{name}] total={n} hit5={hit5} hit10={hit10} "
                  f"desc={desc} avg_rank={avg}", flush=True)

    summary = {
        'collection': settings.milvus_collection,
        'total': totals['total'],
        'hit5': totals['hit5'],
        'hit10': totals['hit10'],
        'hit_via_description': totals['desc'],
        'avg_rank': round(totals['rank_sum'] / totals['total'], 2) if totals['total'] else 0,
        'per_doc': per_doc,
    }
    args.output.write_text(json.dumps(summary, ensure_ascii=False, indent=2),
                           encoding='utf-8')
    print('SUMMARY', json.dumps(summary, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
