import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.app.services.wiki_evidence_repository import load_source_evidence
from backend.db.knowledge_models import KnowledgeBase, KnowledgeChunk, KnowledgeSource


def test_evidence_comes_only_from_scoped_source_and_rejects_truncation():
    engine = create_engine("sqlite://")
    for table in (KnowledgeBase.__table__, KnowledgeSource.__table__, KnowledgeChunk.__table__):
        table.create(engine)
    with Session(engine) as session:
        session.add_all([KnowledgeBase(id="kb1", name="one", created_by="a"),
                         KnowledgeBase(id="kb2", name="two", created_by="a")])
        session.flush()
        session.add(KnowledgeSource(id="s1", knowledge_base_id="kb1", filename="a.pdf",
                                    source_sha256="a" * 64, artifact_path="b" * 32))
        session.flush()
        session.add_all([
            KnowledgeChunk(id="c1", source_id="s1", sequence=0, content="first",
                           start_offset=0, end_offset=5, locators=[]),
            KnowledgeChunk(id="c2", source_id="s1", sequence=1, content="second",
                           start_offset=5, end_offset=11, locators=[]),
        ])
        session.flush()
        evidence = load_source_evidence(session, knowledge_base_id="kb1", source_id="s1")
        assert [item.chunk_id for item in evidence] == ["c1", "c2"]
        assert all(item.document_id == "s1" and item.knowledge_base_id == "kb1"
                   for item in evidence)
        with pytest.raises(LookupError):
            load_source_evidence(session, knowledge_base_id="kb2", source_id="s1")
        with pytest.raises(ValueError, match="batching"):
            load_source_evidence(session, knowledge_base_id="kb1", source_id="s1", max_chunks=1)
    engine.dispose()
