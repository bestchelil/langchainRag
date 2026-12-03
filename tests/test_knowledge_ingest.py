import hashlib

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from backend.app.services.knowledge_ingest import ingest_validated_snapshot
from backend.app.services.knowledge_isolation import ValidatedSnapshot
from backend.db.knowledge_models import KnowledgeBase, KnowledgeChunk, KnowledgeSource
from backend.db.models import DocumentChunk, TechnicalDocument


@pytest.fixture
def session():
    engine = create_engine("sqlite://")
    for table in (KnowledgeBase.__table__, KnowledgeSource.__table__, KnowledgeChunk.__table__,
                  TechnicalDocument.__table__, DocumentChunk.__table__):
        table.create(engine)
    with Session(engine) as session:
        session.add(KnowledgeBase(id="kb1", name="test", created_by="admin"))
        session.commit()
        yield session
    engine.dispose()


def snapshot():
    text = "中文😀sample"
    return ValidatedSnapshot(text, hashlib.sha256(text.encode()).hexdigest(),
                             "builtin", "a" * 64, "b" * 32)


def ingest(session, **kwargs):
    params = dict(knowledge_base_id="kb1", filename="example.pdf", source_sha256="a" * 64,
                  snapshot=snapshot(), chunk_size=4)
    params.update(kwargs)
    return ingest_validated_snapshot(session, **params)


def test_success_stores_only_isolated_records(session):
    source = ingest(session)
    session.commit()
    chunks = session.scalars(select(KnowledgeChunk).where(KnowledgeChunk.source_id == source.id)
                             .order_by(KnowledgeChunk.sequence)).all()
    assert "".join(chunk.content for chunk in chunks) == snapshot().markdown
    assert session.scalar(select(TechnicalDocument.id)) is None
    assert session.scalar(select(DocumentChunk.id)) is None


def test_failure_followed_by_rollback_removes_source_and_chunks(session):
    with pytest.raises(ValueError, match="chunk size"):
        ingest(session, chunk_size=0)
    session.rollback()
    assert session.scalar(select(KnowledgeSource.id)) is None
    assert session.scalar(select(KnowledgeChunk.id)) is None


def test_rejects_unbound_source_before_chunk_creation(session):
    with pytest.raises(ValueError, match="provenance"):
        ingest(session, source_sha256="c" * 64)
    session.rollback()
    assert session.scalar(select(KnowledgeSource.id)) is None
