"""Local project index reset. Defaults to read-only inventory."""
import argparse
import json
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from sqlalchemy import MetaData, Table, create_engine, delete, func, inspect, select, text
from sqlalchemy.engine import make_url

from backend.app.config import get_settings
from backend.app.services.vector_store import get_milvus_client


FIELDS = ['id', 'document_id', 'parent_id', 'seq', 'parent_seq', 'content',
          'content_tokens', 'embedding']


def count_vectors(client, name):
    rows = client.query(name, filter='', output_fields=['count(*)'], consistency_level='Strong')
    return int(rows[0]['count(*)'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    settings = get_settings()
    sql = make_url(settings.database_url)
    local = {'localhost', '127.0.0.1', '::1'}
    name = settings.milvus_collection
    if (sql.get_backend_name() != 'mysql' or sql.host not in local
            or sql.database != 'gov_rag' or urlsplit(settings.milvus_uri).hostname not in local
            or name != 'policy_chunks_v2'):
        raise RuntimeError('Not the verified local project targets')
    engine = create_engine(settings.database_url)
    client = get_milvus_client(settings.milvus_uri)
    with engine.begin() as conn:
        tables = set(inspect(conn).get_table_names())
        doc_name, = tables & {'technical_document', 'policy_document'}
        docs, chunks = [Table(n, MetaData(), autoload_with=conn)
                        for n in (doc_name, 'document_chunk')]
        vectors = count_vectors(client, name)
        counts = {t.name: conn.scalar(select(func.count()).select_from(t)) for t in (docs, chunks)}
        print(json.dumps({'revision': conn.scalar(text('SELECT version_num FROM alembic_version')),
                          **counts, 'vectors': vectors}, ensure_ascii=False), flush=True)
        print(json.dumps([dict(r) for r in conn.execute(select(
            docs.c.id, docs.c.filename, docs.c.status, docs.c.stored_path,
        )).mappings()], ensure_ascii=False), flush=True)
        if not args.apply:
            return
        root = Path('pdf_analysis/acceptance/reset_backups') / datetime.now().strftime('%Y%m%d-%H%M%S-%f')
        root.mkdir(parents=True)
        for table in (docs, chunks):
            rows = [dict(r) for r in conn.execute(select(table)).mappings()]
            if len(rows) != counts[table.name]:
                raise RuntimeError('SQL changed while taking snapshot')
            (root / f'{table.name}.json').write_text(json.dumps(rows, ensure_ascii=False,
                                                                default=str), encoding='utf-8')
        ids = []
        with (root / 'milvus.jsonl').open('w', encoding='utf-8') as out:
            if vectors:
                iterator = client.query_iterator(name, batch_size=128, filter='',
                                                 output_fields=FIELDS, consistency_level='Strong')
                try:
                    while batch := iterator.next():
                        for row in batch:
                            out.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + '\n')
                            ids.append(row['id'])
                finally:
                    iterator.close()
        if len(set(ids)) != vectors or count_vectors(client, name) != vectors:
            raise RuntimeError('Milvus snapshot verification failed; no rows deleted')
        print(f'Backup verified: {root.resolve()}', flush=True)
        for offset in range(0, len(ids), 256):
            client.delete(name, ids=ids[offset:offset + 256])
        if count_vectors(client, name):
            raise RuntimeError('Milvus not empty; SQL transaction not changed')
        conn.execute(delete(chunks))
        conn.execute(delete(docs))
        if any(conn.scalar(select(func.count()).select_from(t)) for t in (docs, chunks)):
            raise RuntimeError('SQL not empty')
    print('Verified empty: project SQL documents/chunks and Milvus vectors', flush=True)


if __name__ == '__main__':
    main()
