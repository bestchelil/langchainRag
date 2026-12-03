import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from backend.app.services.wiki_store import WikiConflictError, edit_page
from backend.db.wiki_models import WikiPage, WikiRevision


@pytest.fixture
def session():
    engine = create_engine("sqlite://")
    WikiPage.__table__.create(engine)
    WikiRevision.__table__.create(engine)
    with Session(engine) as session:
        session.add(WikiPage(
            id="page1", knowledge_base_id="kb1", slug="concept/rag", title="RAG",
            page_type="concept", content="original", version=1,
            evidence_refs=[{"chunk_id": "c1", "document_id": "d1"}],
        ))
        session.commit()
        yield session
    engine.dispose()


def edit(session, **changes):
    args = dict(page_id="page1", knowledge_base_id="kb1", expected_version=1,
                title="RAG", content="updated")
    args.update(changes)
    return edit_page(session, **args)


def test_edit_preserves_previous_content_and_evidence(session):
    assert edit(session).version == 2
    session.commit()
    revision = session.scalar(select(WikiRevision))
    assert revision.content == "original"
    assert revision.version == 1
    assert revision.evidence_refs == [{"chunk_id": "c1", "document_id": "d1"}]
    with pytest.raises(WikiConflictError):
        edit(session)


def test_noop_does_not_create_revision(session):
    assert edit(session, content="original").version == 1
    assert session.scalar(select(WikiRevision)) is None


def test_scope_is_checked_before_edit(session):
    with pytest.raises(LookupError):
        edit(session, knowledge_base_id="other")
    assert session.get(WikiPage, "page1").content == "original"


def test_outer_rollback_restores_page_and_revision(session):
    edit(session)
    session.rollback()
    assert session.get(WikiPage, "page1").content == "original"
    assert session.scalar(select(WikiRevision)) is None
