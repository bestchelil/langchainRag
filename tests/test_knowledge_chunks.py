import hashlib

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from backend.app.services.knowledge_chunks import create_source_chunks, list_source_chunks
from backend.app.services.knowledge_isolation import ValidatedSnapshot
from backend.app.services.weknora_reader import ParsedDocument, SourceSpan
from backend.db.knowledge_models import KnowledgeBase, KnowledgeChunk, KnowledgeSource


@pytest.fixture
def session():
    engine = create_engine("sqlite://")
    for table in (KnowledgeBase.__table__, KnowledgeSource.__table__, KnowledgeChunk.__table__):
        table.create(engine)
    with Session(engine) as session:
        session.add_all([KnowledgeBase(id="kb1", name="one", created_by="a"),
                         KnowledgeBase(id="kb2", name="two", created_by="a")])
        session.flush()
        session.add(KnowledgeSource(id="source1", knowledge_base_id="kb1", filename="x.pdf",
                                    source_sha256="a" * 64, artifact_path="c" * 32))
        session.commit()
        yield session
    engine.dispose()


def parsed():
    return ParsedDocument("中文😀hello", {}, (
        SourceSpan(0, 3, '{"type":"pdf","page":1}'),
        SourceSpan(3, 8, '{"type":"pdf","page":2}'),
    ), (), "a" * 64)


def create(session, **kwargs):
    document = parsed()
    snapshot = ValidatedSnapshot(document.markdown, hashlib.sha256(
        document.markdown.encode("utf-8")
    ).hexdigest(), "builtin", "a" * 64, "c" * 32)
    args = dict(knowledge_base_id="kb1", source_id="source1", parsed=document,
                snapshot=snapshot, chunk_size=4)
    args.update(kwargs)
    return create_source_chunks(session, **args)


def test_preserves_offsets_and_scoped_reads(session):
    chunks = create(session)
    assert [c.content for c in chunks] == ["中文😀h", "ello"]
    assert chunks[0].locators == []  # Unbound locator metadata is not persisted.
    assert [c.start_offset for c in chunks] == [0, 4]
    assert len(list_source_chunks(session, knowledge_base_id="kb1", source_id="source1")) == 2
    with pytest.raises(LookupError):
        list_source_chunks(session, knowledge_base_id="kb2", source_id="source1")
    with pytest.raises(ValueError, match="already"):
        create(session)
    session.rollback()
    assert session.scalar(select(KnowledgeChunk.id)) is None


def test_untrusted_locator_data_does_not_affect_or_leak_into_chunks(session):
    document = ParsedDocument("中文😀hello", {}, (
        SourceSpan(0, 8, "not valid json"),
    ), (), "a" * 64)
    chunks = create(session, parsed=document)
    assert [chunk.content for chunk in chunks] == ["中文😀h", "ello"]
    assert all(chunk.locators == [] for chunk in chunks)


def test_cross_kb_and_artifact_mismatch_fail_without_rows(session):
    with pytest.raises(LookupError):
        create(session, knowledge_base_id="kb2")
    with pytest.raises(ValueError, match="artifact"):
        create(session, parsed=ParsedDocument("altered", {}, (), (), "a" * 64))
    assert session.scalar(select(KnowledgeChunk.id)) is None
