"""Print report summary + per-query detail for new-doc misses."""
import json
from pathlib import Path

r = json.loads(Path('pdf_analysis/acceptance/full_recall_live.json').read_text(encoding='utf-8'))
print('=== negative_controls ===', r['negative_controls'])
print('=== by_group (rrf hit@5/hit@10) ===')
for g, s in r['by_group'].items():
    if 'rrf' not in s:
        print(f"  {g:12s} pos={s.get('positives', 0)} (no positives)")
        continue
    print(f"  {g:12s} pos={s['positives']:2d} hit@5={s['rrf']['hit@5']:2d} hit@10={s['rrf']['hit@10']:2d}")
print('=== new-doc queries 34-48 ===')
for i, q in enumerate(r['queries'], 1):
    if not (34 <= i <= 48):
        continue
    ranks = q['ranks']
    print(f"Q{i:2d} [{q['group']:8s} {q['classification']:18s}] rrf={ranks['rrf']} "
          f"dense={ranks['dense']} bm25={ranks['bm25']} prot={ranks['rrf_protected']}  {q['question']}")
    if q['classification'] in ('candidate_miss', 'fusion_or_top_k', 'missing_gold_in_sql'):
        for t in q['rrf_top10'][:3]:
            print(f"      top: kind={t['kind']:8s} p{t['page']} {t['filename'][:22]:22s} "
                  f"dense_r={t['dense_rank']} sparse_r={t['sparse_rank']} {t['snippet'][:70]!r}")
