"""Live evidence benchmark: judge retrieval, not LLM generation."""
import argparse
import json
import re
import time
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

from sqlalchemy import select

from backend.app.config import get_settings
from backend.app.services import embedding_factory, retrieval_service as retrieval
from backend.app.services.tokenizer_zh import tokenize_zh
from backend.app.services.vector_store import dense_search, sparse_search
from backend.db.models import ChunkRole, DocumentChunk, DocumentStatus, TechnicalDocument
from backend.db.session import get_session_factory

KINDS = {'text': {'text', 'listitem', 'prose', 'heading'},
         'prose': {'text', 'listitem', 'prose', 'heading'},
         'figure': {'figure', 'image', 'caption'}, 'image': {'figure', 'image', 'caption'}}


def norm(value, *, table=False):
    # The structured table renderer inserts ` | ` between cells; do not
    # remove literal pipes in non-table evidence (e.g. C expressions).
    if table:
        value = value.replace(' | ', ' ')
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', value)).casefold()


def matching_ids(evidence, rows_by_filename):
    ids = set()
    for e in evidence:
        needle = norm(e['needle'])
        kind = e.get('kind')
        for c in rows_by_filename[e['filename']]:
            pages = (c.source_metadata or {}).get('pages') or [c.page]
            if e['page'] in pages and (not kind or c.block_type in KINDS.get(kind, {kind})):
                if needle and needle in norm(c.content, table=c.block_type == 'table'):
                    ids.add(c.id)
    return ids


def rank(rows, ids):
    return next((i for i, row in enumerate(rows, 1) if row['id'] in ids), None)


def pack_context(session, hits, cap, budget, gold_rows, evidence):
    primary, used = retrieval.merge_with_budget(
        retrieval._expand_parents(session, hits[:cap]), budget_chars=budget)
    related, _ = retrieval._expand_relations(session, primary, budget_chars=budget - used)
    excerpt_ids = context_ids(primary, gold_rows, evidence)
    relation_ids = context_ids(related, gold_rows, evidence)
    return {'without': bool(excerpt_ids & gold_rows.keys()),
            'with': bool((excerpt_ids | relation_ids) & gold_rows.keys()),
            'primary_count': len(primary), 'related_count': len(related),
            'relation_trace': [(b.source_metadata or {}).get('relation_expansion') for b in related]}


def summary(rows, keys):
    positive = [r for r in rows if r['answerable']]
    n = len(positive)
    if not n:
        return {'positives': 0}
    return {'positives': n, 'sql_covered': sum(r['sql_covered'] for r in positive),
            **{key: {**{f'hit@{k}': sum(bool(r['ranks'][key] and r['ranks'][key] <= k)
                                        for r in positive) for k in (1, 3, 5, 10, 20)},
                     'mrr@10': round(sum(1 / r['ranks'][key] for r in positive
                                        if r['ranks'][key] and r['ranks'][key] <= 10) / n, 4)}
               for key in keys},
            'contexts': {key: {mode: sum(r['contexts'][key][mode] for r in positive)
                               for mode in ('without', 'with')} for key in keys},
            'classification': Counter(r['classification'] for r in positive)}


def context_ids(blocks, ids, evidence):
    """Conservative: exact child view or canonical child excerpt in rendered parent."""
    found = set()
    for block in blocks:
        meta = block.source_metadata or {}
        edge = meta.get('relation_expansion')
        if edge:
            found.add(edge['related_child_id'])
        elif block.truncated:
            found.update(v['id'] for v in block.matching_views if v['content'] == block.content)
        else:
            covered_atoms = set(meta.get('atom_ids', []))
            text = norm(block.content)
            found.update(c.id for c in ids.values()
                         if c.document_id == block.document_id and c.atom_id in covered_atoms
                         and any(e['filename'] == block.filename
                                 and e['page'] in ((c.source_metadata or {}).get('pages') or [c.page])
                                 and norm(e['needle']) in norm(c.content, table=c.block_type == 'table')
                                 and norm(e['needle']) in (norm(block.content, table=True)
                                                          if c.block_type == 'table' else text)
                                 for e in evidence))
    return found


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--gold', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--only-filename', help='Smoke-test positives for a single ready manual')
    args = parser.parse_args()
    questions = json.loads(args.gold.read_text(encoding='utf-8'))
    if args.only_filename:
        questions = [q for q in questions if any(e['filename'] == args.only_filename for e in q['evidence'])]
        if not questions:
            parser.error('no matching questions')
    settings = get_settings()
    model = embedding_factory.create_embedding(settings)
    depth = settings.retrieval_recall_k
    wider = max(depth * 2, 40)
    cap = 5  # default Ask top_k; context benchmark only
    keys = ('dense', 'bm25', 'rrf', 'rrf_wide', 'rrf_low_k', 'rrf_protected')
    rows = []
    with get_session_factory()() as session:
        documents = list(session.scalars(select(TechnicalDocument).where(
            TechnicalDocument.deleted_at.is_(None), TechnicalDocument.status == DocumentStatus.ready)))
        needed = {e['filename'] for q in questions for e in q['evidence']}
        by_name = {d.filename: d.id for d in documents}
        if not needed <= by_name.keys():
            parser.error(f'missing ready gold documents: {sorted(needed - by_name.keys())}')
        rows_by_filename = defaultdict(list)
        names = {d.id: d.filename for d in documents}
        for child in session.scalars(select(DocumentChunk).where(
                DocumentChunk.document_id.in_(names), DocumentChunk.chunk_role == ChunkRole.child)):
            rows_by_filename[names[child.document_id]].append(child)
        for item in questions:
            start = time.perf_counter()
            q = item['question']
            evidence = item['evidence']
            gold_ids = matching_ids(evidence, rows_by_filename)
            gold_rows = {c.id: c for name in {e['filename'] for e in evidence}
                         for c in rows_by_filename[name] if c.id in gold_ids}
            vector = model.embed_query(q)
            tokens = tokenize_zh(q)
            # Real calls at the configured depth; wider queries are separate to avoid
            # approximating ANN's configured-depth results by slicing wider results.
            dense_raw = dense_search(vector, depth, settings=settings)
            bm25_raw = sparse_search(tokens, depth, settings=settings)
            dense_wide = dense_search(vector, wider, settings=settings)
            bm25_wide = sparse_search(tokens, wider, settings=settings)
            lists = {
                'dense': dense_raw, 'bm25': bm25_raw,
                'rrf': retrieval.rrf_fuse(dense_raw, bm25_raw, k=settings.retrieval_rrf_k),
                'rrf_wide': retrieval.rrf_fuse(dense_wide, bm25_wide, k=settings.retrieval_rrf_k),
                'rrf_low_k': retrieval.rrf_fuse(dense_raw, bm25_raw, k=10),
            }
            for hits in lists.values():
                retrieval._backfill_child_source(session, hits)
            lists['rrf_protected'] = retrieval.protect_dense_head(lists['rrf'], top_k=cap)
            contexts = {key: pack_context(session, hits, cap, settings.retrieval_budget_chars,
                                          gold_rows, evidence) for key, hits in lists.items()}
            baseline = contexts['rrf']
            ranks = {key: rank(hits, gold_ids) for key, hits in lists.items()}
            top = lists['rrf'][:10]
            classification = ('unknown_control' if not evidence else 'top10_hit' if ranks['rrf'] and ranks['rrf'] <= 10
                              else 'missing_gold_in_sql' if not gold_ids
                              else 'fusion_or_top_k' if ranks['rrf'] else 'candidate_miss')
            row = {**item, 'answerable': bool(evidence), 'sql_covered': bool(gold_ids),
                   'sql_matching_ids': sorted(gold_ids), 'ranks': ranks, 'classification': classification,
                   'context_without': baseline['without'], 'context_with': baseline['with'],
                   'related_count': baseline['related_count'], 'contexts': contexts,
                   'timing_ms_all_variants': round((time.perf_counter() - start) * 1000),
                   'rrf_top10': [{'filename': names[h['document_id']], 'id': h['id'],
                                  'kind': h['block_type'], 'page': h['page'], 'snippet': h['content'],
                                  'dense_rank': h['dense_rank'], 'sparse_rank': h['sparse_rank'],
                                  'dense_score': h['dense_score'], 'sparse_score': h['sparse_score'],
                                  'rrf_score': h['rrf_score']} for h in top]}
            rows.append(row)
            print(len(rows), item['group'], classification, ranks, flush=True)
            session.rollback()  # release shared row locks after this query
    groups = sorted({r['group'] for r in rows})
    report = {'documents': by_name, 'candidate_depth': depth, 'wide_depth': wider,
              'rrf_k': settings.retrieval_rrf_k, 'context_top_k': cap,
              'metric': 'query-level first hit of a gold document/page/type/substring (alternatives allowed)',
              'context_metric': 'conservative exact indexed excerpt check; not an answer score',
              'summary': summary(rows, keys),
              'by_group': {g: summary([r for r in rows if r['group'] == g], keys) for g in groups},
              'negative_controls': {'count': sum(not r['answerable'] for r in rows),
                                    'returned_candidates': sum(not r['answerable'] and bool(r['rrf_top10']) for r in rows)},
              'queries': rows}
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report['summary'], ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
