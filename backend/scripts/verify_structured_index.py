"""Read-only SQL/Milvus exact parity check for ready structured documents."""
import argparse
import json
from collections import Counter

from sqlalchemy import select

from backend.app.config import get_settings
from backend.app.services.vector_store import _document_rows, get_milvus_client
from backend.db.models import ChunkRole, DocumentChunk, DocumentStatus, TechnicalDocument
from backend.db.session import get_session_factory


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('document_ids', nargs='+')
    args = parser.parse_args()
    settings = get_settings()
    client = get_milvus_client(settings.milvus_uri)
    results = []
    with get_session_factory()() as session:
        for doc_id in args.document_ids:
            doc = session.get(TechnicalDocument, doc_id)
            if doc is None or doc.deleted_at is not None or doc.status != DocumentStatus.ready:
                parser.error(f'{doc_id} is not ready')
            rows = list(session.scalars(select(DocumentChunk).where(DocumentChunk.document_id == doc.id)))
            parents = {r.id: r.seq for r in rows if r.chunk_role == ChunkRole.parent}
            children = [r for r in rows if r.chunk_role == ChunkRole.child]
            expected = {c.id: {'id': c.id, 'document_id': c.document_id, 'parent_id': c.parent_id,
                              'seq': c.seq, 'parent_seq': parents[c.parent_id], 'content': c.content}
                        for c in children}
            actual = _document_rows(client, settings, doc.id)
            with_sources = sum(bool((c.source_metadata or {}).get('source_locations')) for c in children)
            versions = Counter((c.source_metadata or {}).get('rule_version') for c in children)
            results.append({'document_id': doc.id, 'filename': doc.filename, 'parents': len(parents),
                            'children': len(children), 'milvus': len(actual),
                            'chunk_types': Counter(c.block_type for c in children),
                            'versions': versions, 'checkpoint': doc.indexed_chunk_count,
                            'with_sources': with_sources,
                            'parity': actual == expected and len(children) == doc.chunk_count == doc.indexed_chunk_count})
    print(json.dumps(results, ensure_ascii=False, indent=2))
    if not all(r['parity'] and r['with_sources'] == r['children'] for r in results):
        raise SystemExit(1)


if __name__ == '__main__':
    main()
