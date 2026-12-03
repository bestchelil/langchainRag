from dataclasses import replace

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from backend.app.services.wiki_draft_persistence import WikiDraftDuplicateError, persist_draft
from backend.app.services.wiki_evidence import GroundedTopic, WikiEvidence
from backend.app.services.wiki_generate import WikiDraft
from backend.db.knowledge_models import KnowledgeBase, KnowledgeChunk, KnowledgeSource
from backend.db.wiki_models import WikiPage


@pytest.fixture
def session():
    engine = create_engine("sqlite://")
    for table in (KnowledgeBase.__table__, KnowledgeSource.__table__,
                  KnowledgeChunk.__table__, WikiPage.__table__):
        table.create(engine)
    with Session(engine) as db:
        db.add_all([KnowledgeBase(id="kb1", name="one", created_by="a"),
                    KnowledgeBase(id="kb2", name="two", created_by="a")])
        db.flush()
        db.add_all([KnowledgeSource(id="s1", knowledge_base_id="kb1", filename="a",
                                    source_sha256="a" * 64, artifact_path="a"),
                    KnowledgeSource(id="s2", knowledge_base_id="kb2", filename="b",
                                    source_sha256="b" * 64, artifact_path="b")])
        db.flush()
        db.add_all([KnowledgeChunk(id="c1", source_id="s1", sequence=0, content="evidence",
                                   start_offset=0, end_offset=8, locators=[]),
                    KnowledgeChunk(id="c2", source_id="s2", sequence=0, content="foreign",
                                   start_offset=0, end_offset=7, locators=[])])
        db.commit()
        yield db
    engine.dispose()


def draft(title="GPIO", evidence=None, content="Draft"):
    if evidence is None:
        evidence = (WikiEvidence("c1", "s1", "kb1", "evidence"),)
    return WikiDraft(GroundedTopic(title, "concept", (), evidence), content)


def test_insert_uses_safe_slug_and_caller_transaction(session):
    page = persist_draft(session, knowledge_base_id="kb1", draft=draft("../../中文"))
    assert page.slug.startswith("draft-") and len(page.slug) == 70
    assert page.slug[6:].isalnum() and "/" not in page.slug
    assert page.version == 1 and page.evidence_refs == [{"chunk_id": "c1", "document_id": "s1"}]
    session.rollback()
    assert session.scalar(select(WikiPage)) is None


def test_duplicate_does_not_overwrite_edits(session):
    page = persist_draft(session, knowledge_base_id="kb1", draft=draft("  GPIO  "))
    page.content = "user edit"
    session.flush()
    with pytest.raises(WikiDraftDuplicateError):
        persist_draft(session, knowledge_base_id="kb1", draft=draft("gpio", content="replacement"))
    assert page.content == "user edit"
    assert len(session.scalars(select(WikiPage)).all()) == 1


@pytest.mark.parametrize("evidence", [
    (WikiEvidence("c1", "s1", "kb2", "evidence"),),
    (WikiEvidence("c2", "s2", "kb1", "foreign"),),
    (WikiEvidence("c1", "s2", "kb1", "evidence"),),
    (WikiEvidence("missing", "s1", "kb1", "evidence"),),
    (WikiEvidence("c1", "s1", "kb1", "old text"),),
    (WikiEvidence("c1", "s1", "kb1", " "),),
    (),
])
def test_invalid_evidence_fails_before_insert(session, evidence):
    with pytest.raises(ValueError):
        persist_draft(session, knowledge_base_id="kb1", draft=draft(evidence=evidence))
    assert session.scalar(select(WikiPage)) is None


def test_pending_evidence_change_is_revalidated(session):
    session.get(KnowledgeChunk, "c1").content = "changed"
    with pytest.raises(ValueError, match="stale"):
        persist_draft(session, knowledge_base_id="kb1", draft=draft())
    assert session.scalar(select(WikiPage)) is None


def test_invalid_page_and_missing_source_rejected(session):
    with pytest.raises(ValueError):
        persist_draft(session, knowledge_base_id="kb1", draft=draft(content="  "))
    bad = draft()
    with pytest.raises(ValueError):
        persist_draft(session, knowledge_base_id="kb1", draft=replace(
            bad, topic=replace(bad.topic, page_type="published")))
    session.delete(session.get(KnowledgeSource, "s1"))
    with pytest.raises(ValueError):
        persist_draft(session, knowledge_base_id="kb1", draft=draft())
    assert session.scalar(select(WikiPage)) is None
