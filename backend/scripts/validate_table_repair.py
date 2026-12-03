"""Read-only source snapshot -> new Milvus collection and SQLite for table-repair evaluation."""
import argparse
import json
import math
import re
from pathlib import Path

from sqlalchemy import create_engine, select
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session

from backend.app.config import get_settings
from backend.app.services import embedding_factory, vector_store
from backend.app.services.processor import _replace_chunks
from backend.app.services.structured_ingest import plan_structured_pdf
from backend.app.services.tokenizer_zh import tokenize_zh
from backend.db.base import Base
from backend.db.models import ChunkRole, DocumentChunk, DocumentStatus, TechnicalDocument
from backend.db.session import get_session_factory


def copy_row(row):
    return type(row)(**{column.name: getattr(row, column.name) for column in row.__table__.columns})


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--pdf', type=Path, required=True)
    p.add_argument('--bundle', type=Path, required=True)
    p.add_argument('--sqlite', type=Path, required=True)
    p.add_argument('--collection', required=True)
    p.add_argument('--unchanged-control', action='store_true',
                   help='rebuild the original bundle in a fresh collection without glyph changes')
    args = p.parse_args()
    if args.sqlite.exists() or not re.fullmatch(r'qa_table_repair_[a-zA-Z0-9_]+', args.collection):
        p.error('require new SQLite file and a qa_table_repair_ collection name')
    settings = get_settings()
    if args.collection == settings.milvus_collection:
        p.error('cannot write to the source collection')
    client = vector_store.get_milvus_client(settings.milvus_uri)
    if client.has_collection(args.collection):
        p.error('target collection already exists')
    pdf_hash, digest, parents, _ = plan_structured_pdf(args.pdf, args.bundle)
    engine = create_engine(URL.create('sqlite', database=str(args.sqlite.resolve())))
    Base.metadata.create_all(engine)
    target = settings.model_copy(update={'milvus_collection': args.collection})
    vector_store.ensure_collection(client, target)
    with get_session_factory()() as source, Session(engine) as dest:
        documents = list(source.scalars(select(TechnicalDocument).where(
            TechnicalDocument.deleted_at.is_(None), TechnicalDocument.status == DocumentStatus.ready)))
        fixed = next((d for d in documents if d.content_hash == pdf_hash), None)
        if fixed is None:
            raise ValueError('expected a ready source PDF')
        if (fixed.structured_bundle_digest == digest) != args.unchanged_control:
            raise ValueError('control requires the original bundle; repair requires a changed bundle')
        for d in documents:
            clone_doc = copy_row(d)
            dest.add(clone_doc)
            dest.commit()
            if d.id != fixed.id:
                for chunk in source.scalars(select(DocumentChunk).where(DocumentChunk.document_id == d.id)):
                    dest.add(copy_row(chunk))
                dest.commit()
            else:
                _replace_chunks(dest, clone_doc, parents, digest, bump_version=True, deterministic=True)
                clone_doc.structured_bundle_digest = digest
                dest.commit()
            parent_seqs = dict(dest.execute(select(DocumentChunk.id, DocumentChunk.seq).where(
                DocumentChunk.document_id == d.id, DocumentChunk.chunk_role == ChunkRole.parent)).all())
            expected = {c.id: {'id': c.id, 'document_id': c.document_id, 'parent_id': c.parent_id,
                               'seq': c.seq, 'parent_seq': parent_seqs[c.parent_id], 'content': c.content}
                        for c in dest.scalars(select(DocumentChunk).where(
                            DocumentChunk.document_id == d.id, DocumentChunk.chunk_role == ChunkRole.child))}
            iterator = client.query_iterator(collection_name=settings.milvus_collection,
                filter=f'document_id == {json.dumps(d.id)}', batch_size=100, consistency_level='Strong',
                output_fields=['id', 'document_id', 'parent_id', 'seq', 'parent_seq',
                               'content', 'content_tokens', 'embedding'])
            cache = {}
            try:
                while batch := iterator.next():
                    if d.id == fixed.id:
                        for r in batch:
                            cache[r['content']] = r['embedding']
                    else:
                        client.upsert(collection_name=args.collection, data=batch)
            finally:
                iterator.close()
            missing = []
            if d.id == fixed.id:
                missing = sorted({r['content'] for r in expected.values()} - cache.keys())
                # Vector copies are safe only for byte-for-byte identical indexed texts.
                embedder = embedding_factory.create_embedding(settings)
                for start in range(0, len(missing), 64):
                    texts = missing[start:start + 64]
                    vectors = embedder.embed_documents(texts)
                    if any(len(v) != settings.embedding_dim or not all(map(math.isfinite, v))
                           or not any(v) for v in vectors):
                        raise ValueError('invalid new embedding')
                    cache.update(zip(texts, vectors, strict=True))
                rows = list(expected.values())
                for start in range(0, len(rows), 100):
                    client.upsert(collection_name=args.collection, data=[
                        {**r, 'content_tokens': tokenize_zh(r['content']), 'embedding': cache[r['content']]}
                        for r in rows[start:start + 100]])
            if vector_store._document_rows(client, target, d.id) != expected:
                raise RuntimeError(f'isolated SQL/Milvus parity failed: {d.id}')
            clone_doc.indexed_chunk_count = len(expected)
            clone_doc.status = DocumentStatus.ready
            dest.commit()
            print(d.id, 'children', len(expected), 'new_embeddings', len(missing), flush=True)


if __name__ == '__main__':
    main()
