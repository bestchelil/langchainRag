import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.app.api import wiki_pages
from backend.app.api.wiki_pages import authorize_wiki_generation
from backend.app.security import get_current_user
from backend.db.knowledge_models import KnowledgeBase, KnowledgeChunk, KnowledgeSource
from backend.db.models import Role, User
from backend.db.session import get_db
from backend.db.wiki_models import WikiPage, WikiRevision


@pytest.fixture
def setup(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    for cls in (KnowledgeBase, KnowledgeSource, KnowledgeChunk, WikiPage, WikiRevision):
        cls.__table__.create(engine)
    with Session(engine) as session:
        session.add_all(
            [
                KnowledgeBase(id="k1", name="one", created_by="a"),
                KnowledgeBase(id="k2", name="two", created_by="a"),
            ]
        )
        session.add_all(
            [
                KnowledgeSource(
                    id="s1",
                    knowledge_base_id="k1",
                    filename="one",
                    source_sha256="a",
                    artifact_path="secret",
                ),
                KnowledgeSource(
                    id="s2",
                    knowledge_base_id="k2",
                    filename="two",
                    source_sha256="b",
                    artifact_path="secret",
                ),
            ]
        )
        session.add_all(
            [
                KnowledgeChunk(
                    id="c1",
                    source_id="s1",
                    sequence=0,
                    start_offset=0,
                    end_offset=4,
                    content="text",
                    locators=[],
                ),
                KnowledgeChunk(
                    id="c2",
                    source_id="s2",
                    sequence=0,
                    start_offset=0,
                    end_offset=5,
                    content="other",
                    locators=[],
                ),
            ]
        )
        session.commit()
    app = FastAPI()
    app.include_router(wiki_pages.router)

    def db():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_db] = db
    app.dependency_overrides[get_current_user] = lambda: User(
        id="a", username="admin", role=Role.admin
    )
    app.dependency_overrides[authorize_wiki_generation] = lambda: ("test-token", "a")
    monkeypatch.setattr(wiki_pages, "_reauthorize_wiki_generation", lambda auth: None)
    calls = []
    monkeypatch.setattr(
        wiki_pages, "create_model", lambda **kwargs: calls.append("model") or object()
    )

    async def invoke(model, prompt):
        calls.append(prompt)
        if len(calls) == 2:
            return '[{"title":"Topic","page_type":"concept","chunk_ids":["c1"]}]', None
        return "review text", None

    monkeypatch.setattr(wiki_pages, "invoke_text", invoke)
    with TestClient(app) as client:
        yield client, engine, app, calls
    engine.dispose()


URL = "/knowledge-bases/k1/wiki-pages/generate"
PAYLOAD = {"source_id": "s1", "confirm_model_costs": True}


def test_success_and_duplicate(setup):
    client, engine, _, calls = setup
    response = client.post(URL, json=PAYLOAD)
    assert response.status_code == 200
    assert response.json()["status"] == "needs_review"
    page = response.json()["drafts"][0]
    assert page["evidence_refs"] == [{"chunk_id": "c1", "document_id": "s1"}]
    assert page["content"] == "review text"
    assert len(calls) == 3
    calls.clear()
    assert client.post(URL, json=PAYLOAD).status_code == 409
    with Session(engine) as session:
        assert len(session.scalars(select(WikiPage)).all()) == 1
        assert session.scalar(select(WikiRevision)) is None


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"source_id": "s1"},
        {"source_id": "s1", "confirm_model_costs": False},
        {"source_id": "s1", "confirm_model_costs": 1},
        {"source_id": "s1", "confirm_model_costs": "true"},
        {**PAYLOAD, "publish": True},
    ],
)
def test_consent_required(setup, body):
    client, _, _, calls = setup
    assert client.post(URL, json=body).status_code == 422
    assert calls == []


def test_mocked_authorization_scope_and_role_overrides(setup):
    client, _, app, calls = setup
    for role in (Role.viewer, Role.uploader):
        def reject_role(role=role):
            if role != Role.admin:
                raise HTTPException(status_code=403, detail="权限不足")
            return ("test-token", "a")
        app.dependency_overrides[authorize_wiki_generation] = reject_role
        assert client.post(URL, json=PAYLOAD).status_code == 403
    app.dependency_overrides.pop(authorize_wiki_generation)
    assert client.post(URL, json=PAYLOAD).status_code == 401
    app.dependency_overrides[authorize_wiki_generation] = lambda: ("test-token", "a")
    assert client.post(URL, json={**PAYLOAD, "source_id": "s2"}).status_code == 404
    assert (
        client.post("/knowledge-bases/missing/wiki-pages/generate", json=PAYLOAD).status_code == 404
    )
    assert calls == []


def test_failure_rolls_back_and_sanitizes(setup, monkeypatch):
    client, engine, _, _ = setup
    original = wiki_pages.persist_draft

    def fail_after_write(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("private token and SQL")

    monkeypatch.setattr(wiki_pages, "persist_draft", fail_after_write)
    response = client.post(URL, json=PAYLOAD)
    assert response.status_code == 500
    assert "private" not in response.text
    with Session(engine) as session:
        assert session.scalars(select(WikiPage)).all() == []


def test_model_calls_release_database_connection(setup, monkeypatch):
    client, engine, _, _ = setup
    checked_out = set()

    def checkout(connection, record, proxy):
        checked_out.add(id(record))

    def checkin(connection, record):
        checked_out.discard(id(record))

    calls = []

    async def invoke(model, prompt):
        assert not checked_out
        calls.append(prompt)
        if len(calls) == 1:
            return '[{"title":"Topic","page_type":"concept","chunk_ids":["c1"]}]', None
        return "review text", None

    event.listen(engine, "checkout", checkout)
    event.listen(engine, "checkin", checkin)
    monkeypatch.setattr(wiki_pages, "invoke_text", invoke)
    try:
        assert client.post(URL, json=PAYLOAD).status_code == 200
        assert not checked_out
    finally:
        event.remove(engine, "checkout", checkout)
        event.remove(engine, "checkin", checkin)


def test_mutated_evidence_is_rejected_after_model_call(setup, monkeypatch):
    client, engine, _, _ = setup
    calls = 0

    async def invoke(model, prompt):
        nonlocal calls
        calls += 1
        if calls == 1:
            with Session(engine) as session:
                session.get(KnowledgeChunk, "c1").content = "changed after model input"
                session.commit()
            return '[{"title":"Topic","page_type":"concept","chunk_ids":["c1"]}]', None
        return "review text", None

    monkeypatch.setattr(wiki_pages, "invoke_text", invoke)
    assert client.post(URL, json=PAYLOAD).status_code == 500
    with Session(engine) as session:
        assert session.scalars(select(WikiPage)).all() == []


def test_foreign_model_citation_fails_closed(setup, monkeypatch):
    client, engine, _, _ = setup

    async def invoke(model, prompt):
        return '[{"title":"Secret","page_type":"concept","chunk_ids":["c2"]}]', None

    monkeypatch.setattr(wiki_pages, "invoke_text", invoke)
    assert client.post(URL, json=PAYLOAD).status_code == 500
    with Session(engine) as session:
        assert session.scalars(select(WikiPage)).all() == []
