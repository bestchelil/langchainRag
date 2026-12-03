import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.app.api.wiki_pages import router
from backend.app.security import get_current_user
from backend.db.knowledge_models import KnowledgeBase, KnowledgeChunk, KnowledgeSource
from backend.db.models import Role, User
from backend.db.session import get_db
from backend.db.wiki_models import WikiPage, WikiRevision


@pytest.fixture
def setup():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    for table in (KnowledgeBase, KnowledgeSource, KnowledgeChunk, WikiPage, WikiRevision):
        table.__table__.create(engine)
    with Session(engine) as s:
        s.add_all(
            [
                KnowledgeBase(id="k1", name="one", created_by="a"),
                KnowledgeBase(id="k2", name="two", created_by="a"),
            ]
        )
        s.add_all(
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
        s.add_all(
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
                    end_offset=4,
                    content="other",
                    locators=[],
                ),
            ]
        )
        s.add(
            WikiPage(
                id="p1",
                knowledge_base_id="k1",
                slug="concept/a",
                title="A",
                page_type="concept",
                content="old",
                version=1,
                evidence_refs=[{"chunk_id": "c1", "document_id": "s1"}],
            )
        )
        s.commit()
    app = FastAPI()
    app.include_router(router)

    def get_session():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_db] = get_session
    app.dependency_overrides[get_current_user] = lambda: User(
        id="a", username="admin", role=Role.admin
    )
    with TestClient(app) as client:
        yield client, engine, app
    engine.dispose()


def test_read_edit_and_conflict(setup):
    client, engine, _ = setup
    base = "/knowledge-bases/k1/wiki-pages"
    assert client.get(base).json()[0]["content"] == "old"
    assert client.get(base + "/p1").json()["evidence_refs"] == [
        {"chunk_id": "c1", "document_id": "s1"}
    ]
    payload = {"expected_version": 1, "title": "New", "content": "reviewed"}
    assert client.put(base + "/p1", json=payload).json()["version"] == 2
    assert client.put(base + "/p1", json=payload).status_code == 409
    with Session(engine) as s:
        revision = s.scalar(select(WikiRevision))
        assert revision.content == "old" and revision.evidence_refs[0]["chunk_id"] == "c1"
    assert (
        client.put(base + "/p1", json={**payload, "expected_version": 2, "title": " "}).status_code
        == 422
    )


def test_scope_and_role(setup):
    client, _, app = setup
    base = "/knowledge-bases/k1/wiki-pages"
    assert client.get("/knowledge-bases/k2/wiki-pages/p1").status_code == 404
    assert (
        client.put(
            "/knowledge-bases/k2/wiki-pages/p1",
            json={"expected_version": 1, "title": "x", "content": "x"},
        ).status_code
        == 404
    )
    assert client.get("/knowledge-bases/missing/wiki-pages").status_code == 404
    for role in (Role.viewer, Role.uploader):
        app.dependency_overrides[get_current_user] = lambda role=role: User(
            id="u", username="u", role=role
        )
        assert client.get(base).status_code == 403
        assert client.get(base + "/p1").status_code == 403
        assert (
            client.put(
                base + "/p1", json={"expected_version": 1, "title": "x", "content": "x"}
            ).status_code
            == 403
        )
    app.dependency_overrides.pop(get_current_user)
    assert client.get(base).status_code == 401


def test_diagnostics_mixed_pages_pagination_and_redaction(setup):
    client, engine, _ = setup
    with Session(engine) as s:
        s.add_all(
            [
                WikiPage(
                    id="p2", knowledge_base_id="k1", slug="concept/b", title="B",
                    page_type="concept", content="secret body",
                    evidence_refs=[{"chunk_id": "missing", "document_id": "s1"}],
                ),
                WikiPage(
                    id="p3", knowledge_base_id="k1", slug="concept/c", title="C",
                    page_type="concept", content="third",
                    evidence_refs=[{"chunk_id": "c1", "document_id": "s1"}],
                ),
            ]
        )
        s.commit()
    base = "/knowledge-bases/k1/wiki-pages/diagnostics"
    first = client.get(base, params={"limit": 2, "offset": 0})
    assert first.status_code == 200
    assert [row["id"] for row in first.json()] == ["p1", "p2"]
    assert first.json()[0]["status"] == "valid"
    assert first.json()[0]["title"] == "A"
    invalid = first.json()[1]
    assert invalid == {"id": "p2", "status": "invalid"}
    assert all(secret not in first.text for secret in ("secret body", "missing"))
    second = client.get(base, params={"limit": 2, "offset": 2})
    assert [row["id"] for row in second.json()] == ["p3"]
    assert second.json()[0]["status"] == "valid"


def test_diagnostics_requires_admin(setup):
    client, _, app = setup
    base = "/knowledge-bases/k1/wiki-pages/diagnostics"
    for role in (Role.viewer, Role.uploader):
        app.dependency_overrides[get_current_user] = lambda role=role: User(
            id="u", username="u", role=role
        )
        assert client.get(base).status_code == 403
    app.dependency_overrides.pop(get_current_user)
    assert client.get(base).status_code == 401


@pytest.mark.parametrize(
    "refs",
    [
        [],
        [{"chunk_id": "c2", "document_id": "s2"}],
        [{"chunk_id": "c1", "document_id": "s2"}],
        [{"chunk_id": "missing", "document_id": "s1"}],
        [{"chunk_id": "c1"}],
    ],
)
def test_invalid_evidence_fails_closed(setup, refs):
    client, engine, _ = setup
    with Session(engine) as s:
        s.get(WikiPage, "p1").evidence_refs = refs
        s.commit()
    base = "/knowledge-bases/k1/wiki-pages"
    assert client.get(base).status_code == 409
    assert client.get(base + "/p1").status_code == 409
    assert (
        client.put(
            base + "/p1", json={"expected_version": 1, "title": "x", "content": "x"}
        ).status_code
        == 409
    )
    with Session(engine) as s:
        assert s.get(WikiPage, "p1").content == "old"
        assert s.scalar(select(WikiRevision)) is None
