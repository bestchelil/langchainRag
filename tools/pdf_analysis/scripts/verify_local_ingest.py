"""Verify persisted LVGL evidence and exercise real Redis and retrieval."""
import json
import math
from collections import Counter
from uuid import uuid4

from kombu import Queue
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from backend.app.core.celery_app import celery_app
from backend.app.services.retrieval_service import hybrid_retrieve
from backend.app.services.vector_store import get_milvus_client
from backend.db.models import ChunkRole, DocumentChunk, TechnicalDocument
from pdf_analysis.scripts.run_local_ingest import ROOT, acceptance_settings

CASES = [
    ('semantic', '界面渲染时先把像素画到一块内存，再交给屏幕驱动发送，这块内存怎么配置？', ['绘制缓冲区', '显示驱动']),
    ('api', 'lv_disp_get_offset_y() 返回什么？', ['lv_disp_get_offset_y()', '垂直偏移']),
    ('input', '怎样把触摸坐标交给图形库读取？', ['touchpad_read']),
    ('rotation', '屏幕方向能否在运行期间修改？', ['lv_disp_set_rotation']),
    ('rare_code', 'ESP_ERROR_CHECK', ['ESP_ERROR_CHECK']),
]


def redis_roundtrip():
    key = f'lvgl_accept_{uuid4().hex}'
    with celery_app.connection_for_write() as connection, connection.channel() as ch:
        queue = Queue(key, routing_key=key, channel=ch, auto_delete=True)
        queue.declare()
        try:
            connection.Producer(channel=ch).publish({'probe': key}, routing_key=key, serializer='json')
            msg = queue.get(no_ack=False)
            assert msg and msg.payload == {'probe': key}
            msg.ack()
        finally:
            queue.delete()
    backend = celery_app.backend
    backend.store_result(key, {'probe': key}, 'SUCCESS')
    try:
        assert backend.get_task_meta(key)['result'] == {'probe': key}
    finally:
        backend.forget(key)
    return {'broker_db0_publish_get_ack': True, 'result_db1_store_read': True}


def main():
    s = acceptance_settings()
    engine = create_engine(s.database_url)
    receipt = json.loads((ROOT / 'ingest.json').read_text(encoding='utf-8'))
    client = get_milvus_client(s.milvus_uri)
    report = {'ingest': receipt, 'redis': redis_roundtrip(), 'queries': []}
    with Session(engine) as session:
        doc = session.get(TechnicalDocument, receipt['id'])
        rows = list(session.scalars(select(DocumentChunk).where(DocumentChunk.document_id == doc.id)))
        children = {r.id: r for r in rows if r.chunk_role == ChunkRole.child}
        parents = {r.id: r for r in rows if r.chunk_role == ChunkRole.parent}
        types = Counter(p.block_type for p in parents.values())
        assert types['code'] == 23 and types['image'] == 26 and types['table'] == 17
        assert sum(p.block_type == 'code' and len(p.source_metadata['pages']) > 1 for p in parents.values()) == 7
        table = next(p for p in parents.values() if p.anchor_id == 'table:T06')
        tab_rows = table.source_metadata['metadata']['rows']
        assert len(tab_rows) == 23 and table.source_metadata['pages'] == [25, 26]
        assert any(c.parent_id == table.id and c.source_metadata['pages'] == [26] for c in children.values())
        assert 'lv_disp_get_offset_x()' in table.content and 'lv_disp_get_offset_y()' in table.content
        assert doc.status.value == 'ready' and doc.indexed_chunk_count == doc.chunk_count == len(children)
        vectors = client.query(collection_name=s.milvus_collection, filter=f'document_id == "{doc.id}"',
                               output_fields=['id', 'parent_id', 'seq', 'content', 'embedding'],
                               consistency_level='Strong', limit=1000)
        assert {v['id'] for v in vectors} == set(children) and len(vectors) == len(children)
        for v in vectors:
            c = children[v['id']]
            assert (v['parent_id'], v['seq'], v['content']) == (c.parent_id, c.seq, c.content)
            assert len(v['embedding']) == s.embedding_dim
            assert all(math.isfinite(x) for x in v['embedding']) and any(v['embedding'])
        assert all((s.upload_path / p.source_metadata['metadata']['asset_key']).is_file()
                   for p in parents.values() if p.block_type == 'image')
        report['sql_milvus'] = {'parents': len(parents), 'types': dict(types), 'children': len(children),
                                'vector_dimension': s.embedding_dim, 'all_id_parent_seq_content_match': True,
                                'child_strategies': dict(Counter(c.source_metadata['strategy'] for c in children.values())),
                                'mysql_revision': session.scalar(text('SELECT version_num FROM alembic_version'))}
        for name, query, expected in CASES:
            result = hybrid_retrieve(session, query, top_k=5, settings=s)
            found = []
            for hit in result.sources:
                meta = hit['source_metadata']
                assert hit['document_id'] == doc.id and hit['id'] in children
                found.append({k: hit.get(k) for k in ('id', 'anchor_id', 'block_type', 'dense_rank', 'sparse_rank', 'rrf_score')} |
                             {'pages': meta['pages'], 'strategy': meta['strategy'],
                              'title_path': meta['title_path'], 'content': hit['content']})
            rank = next((i for i, h in enumerate(found, 1)
                         if all(term in h['content'] for term in expected)), None)
            report['queries'].append({'case': name, 'query': query, 'expected': expected,
                                      'first_evidence_rank': rank, 'top5': found,
                                      'context_chars': result.context_chars,
                                      'contexts': [{'pages': p.source_metadata['pages'], 'anchor_id': p.anchor_id,
                                                    'truncated': p.truncated} for p in result.context_blocks]})
    (ROOT / 'verification.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({**report, 'queries': [{'case': q['case'],
        'first_evidence_rank': q['first_evidence_rank'], 'top5': [
        [h['anchor_id'], h['pages'], h['dense_rank'], h['sparse_rank']] for h in q['top5']]}
        for q in report['queries']]}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
