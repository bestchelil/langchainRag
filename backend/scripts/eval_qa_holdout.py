"""Run the configured Ask service on frozen PDF gold, saving traces for human grading."""
import argparse
import asyncio
import json
import re
from pathlib import Path
from time import perf_counter

from sqlalchemy import select

from backend.app.config import get_settings
from backend.app.services.qa_service import QaError, ask_question
from backend.db.models import ChunkRole, DocumentChunk, TechnicalDocument
from backend.db.session import get_session_factory
from backend.scripts.eval_multi_recall import KINDS, norm


def matching(row, gold, *, check_type):
    meta = row.get('source_metadata') or {}
    pages = meta.get('pages') or [row['page']]
    kind = gold.get('kind')
    return (row['filename'] == gold['filename'] and gold['page'] in pages
            and (not check_type or not kind or row['block_type'] in KINDS.get(kind, {kind}))
            and norm(gold['needle']) in norm(row['content'], table=kind == 'table'))


def citation_header(row):
    page = f" · 第{row['page']}页" if row['page'] else ''
    return f"【{row['filename']} · 父块#{row['parent_seq'] + 1}{page}】"


async def run(gold, output):
    settings = get_settings()
    report = {'settings': {'top_k': 5, 'recall_k': settings.retrieval_recall_k,
                           'rrf_k': settings.retrieval_rrf_k, 'relations': settings.retrieval_relation_expansion_enabled,
                           'budget_chars': settings.retrieval_budget_chars, 'model': settings.deepseek_model,
                           'temperature': settings.deepseek_temperature}, 'cases': []}
    filenames = {e['filename'] for item in gold for e in item['evidence']}
    inventory = {name: [] for name in filenames}
    with get_session_factory()() as session:
        for chunk, filename in session.execute(
            select(DocumentChunk, TechnicalDocument.filename)
            .join(TechnicalDocument, DocumentChunk.document_id == TechnicalDocument.id)
            .where(TechnicalDocument.filename.in_(filenames), TechnicalDocument.deleted_at.is_(None),
                   DocumentChunk.chunk_role == ChunkRole.child)
        ):
            inventory[filename].append({'filename': filename, 'page': chunk.page,
                                        'source_metadata': chunk.source_metadata,
                                        'block_type': chunk.block_type, 'content': chunk.content})
    for item in gold:
        start = perf_counter()
        row = {**item}
        with get_session_factory()() as session:
            try:
                result = await ask_question(item['question'], session=session, top_k=5, settings=settings)
            except QaError:
                result = {'status': 'failed', 'error_code': 'RETRIEVAL_FAILED', 'answer': '',
                          'sources': [], 'context_blocks': []}
            ids = {s['document_id'] for s in result['sources'] if not s['filename']}
            if ids:
                names = dict(session.execute(select(TechnicalDocument.id, TechnicalDocument.filename)
                                             .where(TechnicalDocument.id.in_(ids))).all())
                for source in result['sources']:
                    if not source['filename']:
                        source['filename'] = names.get(source['document_id'])
        row.update(result)
        source_ranks = [[s['rank'] for s in result['sources'] if matching(s, e, check_type=True)]
                        for e in item['evidence']]
        context_hits = [[i for i, b in enumerate(result['context_blocks']) if matching(b, e, check_type=False)]
                        for e in item['evidence']]
        citations = re.findall(r'【[^】\n]*父块#[^】\n]*】', result['answer'])
        headers = [citation_header(b) for b in result['context_blocks']]
        sql_evidence = [any(matching(s, e, check_type=True) for s in inventory[e['filename']])
                        for e in item['evidence']]
        context_primary = [any(not (result['context_blocks'][i].get('source_metadata') or {}).get('relation_expansion')
                               for i in hits) for hits in context_hits]
        row.update(source_ranks=source_ranks, context_match_indices=context_hits,
                   context_primary=context_primary, sql_evidence=sql_evidence,
                   citations=citations, invalid_citation_headers=[c for c in citations if c not in headers],
                   elapsed_ms=round((perf_counter() - start) * 1000))
        report['cases'].append(row)
        positive = [r for r in report['cases'] if r['evidence']]
        negative = [r for r in report['cases'] if not r['evidence']]
        report['summary'] = {'positive': len(positive), 'negative': len(negative),
                             'top5_any': sum(any(r['source_ranks']) for r in positive),
                             'top5_all': sum(all(r['source_ranks']) for r in positive),
                             'context_all': sum(all(r['context_match_indices']) for r in positive),
                             'generated': sum(r['status'] == 'generated' for r in report['cases']),
                             'retrieval_only': sum(r['status'] == 'retrieval_only' for r in report['cases']),
                             'retrieval_failed': sum(r['status'] == 'failed' for r in report['cases']),
                             'negative_returned_candidates': sum(bool(r['sources']) for r in negative)}
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(item['id'], result['status'], source_ranks, context_hits, row['elapsed_ms'], flush=True)
    print(json.dumps(report['summary']), flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--gold', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    args = p.parse_args()
    gold = json.loads(args.gold.read_text(encoding='utf-8'))
    if len({item['id'] for item in gold}) != len(gold):
        p.error('duplicate case id')
    if any(not norm(e['needle']) or e['page'] < 1 for item in gold for e in item['evidence']):
        p.error('empty needle or invalid 1-based page')
    asyncio.run(run(gold, args.output))


if __name__ == '__main__':
    main()
