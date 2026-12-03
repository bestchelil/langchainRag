"""Run the real LVGL import in a dedicated schema and collection on the local stack."""
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from backend.app.config import get_settings
from backend.app.services.structured_ingest import ingest_structured_pdf

SCHEMA = 'gov_rag_lvgl_accept_20261124'
COLLECTION = 'lvgl_accept_20261124'
ROOT = Path('pdf_analysis/acceptance').resolve()
BUNDLE = ROOT / 'bundle'


def acceptance_settings():
    s = get_settings()
    sql = make_url(s.database_url)
    local = {'127.0.0.1', 'localhost', '::1'}
    assert sql.get_backend_name() == 'mysql' and sql.host in local
    assert urlsplit(s.milvus_uri).hostname in local
    return s.model_copy(update={
        'database_url': sql.set(database=SCHEMA).render_as_string(hide_password=False),
        'milvus_collection': COLLECTION,
        'upload_path': ROOT / 'uploads',
        'milvus_batch_size': 32,
    })


def main():
    s = acceptance_settings()
    original = create_engine(get_settings().database_url)
    with original.connect() as con:
        con.execute(text(f'CREATE DATABASE IF NOT EXISTS `{SCHEMA}` CHARACTER SET utf8mb4'))
    original.dispose()
    engine = create_engine(s.database_url)
    tables = inspect(engine).get_table_names()
    if tables and 'alembic_version' not in tables:
        raise RuntimeError('Unexpected tables in acceptance schema')
    os.environ['DATABASE_URL'] = s.database_url
    command.upgrade(Config('alembic.ini'), 'head')
    manifest = json.loads((BUNDLE / 'elements.json').read_text(encoding='utf-8'))
    with Session(engine) as session:
        row = ingest_structured_pdf(session, Path(manifest['pdf']), BUNDLE, settings=s)
        data = {'id': row.id, 'status': row.status.value, 'children': row.chunk_count,
                'indexed': row.indexed_chunk_count, 'index_version': row.index_version,
                'schema': SCHEMA, 'collection': COLLECTION}
        (ROOT / 'ingest.json').write_text(json.dumps(data, indent=2), encoding='utf-8')
        print(json.dumps(data))
    engine.dispose()


if __name__ == '__main__':
    main()
