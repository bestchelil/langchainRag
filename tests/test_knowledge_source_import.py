import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from backend.app.services.knowledge_isolation import ValidatedSnapshot
from backend.app.services.knowledge_source_import import register_source
from backend.db.knowledge_models import KnowledgeBase, KnowledgeSource


def test_registration_is_isolated_and_rollbackable():
    engine = create_engine("sqlite://")
    KnowledgeBase.__table__.create(engine)
    KnowledgeSource.__table__.create(engine)
    with Session(engine) as session:
        session.add(KnowledgeBase(id="kb1", name="test", created_by="admin"))
        session.commit()
        snapshot = ValidatedSnapshot("content", "b" * 64, "builtin", "a" * 64, "c" * 32)
        source = register_source(session, knowledge_base_id="kb1", filename="a.pdf",
                                 source_sha256="a" * 64, snapshot_id="c" * 32,
                                 snapshot=snapshot)
        assert source.artifact_path == "c" * 32
        with pytest.raises(ValueError, match="already registered"):
            register_source(session, knowledge_base_id="kb1", filename="a.pdf",
                            source_sha256="a" * 64, snapshot_id="c" * 32,
                            snapshot=snapshot)
        session.rollback()
        assert session.scalar(select(KnowledgeSource)) is None
    engine.dispose()


def test_registration_rejects_unknown_kb_and_paths():
    engine = create_engine("sqlite://")
    KnowledgeBase.__table__.create(engine)
    KnowledgeSource.__table__.create(engine)
    with Session(engine) as session:
        snapshot = ValidatedSnapshot("content", "b" * 64, "builtin", "a" * 64, "c" * 32)
        with pytest.raises(LookupError):
            register_source(session, knowledge_base_id="missing", filename="a.pdf",
                            source_sha256="a" * 64, snapshot_id="c" * 32,
                            snapshot=snapshot)
        session.add(KnowledgeBase(id="kb1", name="test", created_by="admin"))
        session.flush()
        with pytest.raises(ValueError, match="identifier does not match"):
            register_source(session, knowledge_base_id="kb1", filename="a.pdf",
                            source_sha256="a" * 64, snapshot_id="d" * 32,
                            snapshot=snapshot)
        for bad in (None, "d" * 64):
            with pytest.raises(ValueError, match="provenance"):
                register_source(session, knowledge_base_id="kb1", filename="a.pdf",
                                source_sha256="a" * 64, snapshot_id="c" * 32,
                                snapshot=ValidatedSnapshot(
                                    "content", "b" * 64, "builtin", bad, "c" * 32,
                                ))
        with pytest.raises(ValueError, match="filename"):
            register_source(session, knowledge_base_id="kb1", filename="../a.pdf",
                            source_sha256="a" * 64, snapshot_id="c" * 32,
                            snapshot=snapshot)
    engine.dispose()
