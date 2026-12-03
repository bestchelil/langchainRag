import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.app.api.knowledge_bases import router
from backend.app.security import get_current_user
from backend.db.knowledge_models import (
    KnowledgeBase,
    KnowledgeBaseMember,
    KnowledgeChunk,
    KnowledgeSource,
)
from backend.db.models import Role, User
from backend.db.session import get_db


@pytest.fixture
def setup():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    for table in (
        KnowledgeBase.__table__,
        KnowledgeBaseMember.__table__,
        KnowledgeSource.__table__,
        KnowledgeChunk.__table__,
    ):
        table.create(engine)
    with Session(engine) as session:
        session.add_all(
            [
                KnowledgeBase(id="a", name="A", created_by="admin"),
                KnowledgeBase(id="b", name="B", created_by="admin"),
            ]
        )
        session.commit()
    app = FastAPI()
    app.include_router(router)

    def db():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_db] = db
    app.dependency_overrides[get_current_user] = lambda: User(
        id="admin", username="admin", role=Role.admin, disabled=False
    )
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client, engine, app
    engine.dispose()


def upload(client, name="test.txt", data=b"hello isolated world", kb="a"):
    return client.post(f"/knowledge-bases/{kb}/sources", files={"file": (name, data, "text/plain")})


def test_import_and_scope(setup):
    client, engine, _ = setup
    result = upload(client)
    assert result.status_code == 201
    source = result.json()["id"]
    assert client.get("/knowledge-bases/a/sources").json() == [result.json()]
    assert client.get("/knowledge-bases/b/sources").json() == []
    assert client.get(f"/knowledge-bases/b/sources/{source}/chunks").status_code == 404
    assert (
        client.get(f"/knowledge-bases/a/sources/{source}/chunks").json()[0]["content"]
        == "hello isolated world"
    )
    assert (
        client.get("/knowledge-bases/a/search-literal?q=isolated").json()[0]["source_id"] == source
    )
    assert client.get("/knowledge-bases/b/search-literal?q=isolated").json() == []
    assert upload(client).status_code in (400, 409)
    with Session(engine) as session:
        assert len(session.scalars(select(KnowledgeSource)).all()) == 1
        assert len(session.scalars(select(KnowledgeChunk)).all()) == 1


def test_permissions_and_validation(setup):
    client, engine, app = setup
    for role in (Role.viewer, Role.uploader):
        app.dependency_overrides[get_current_user] = lambda role=role: User(
            id="u", username="u", role=role, disabled=False
        )
        assert upload(client).status_code == 403
    app.dependency_overrides[get_current_user] = lambda: User(
        id="admin", username="a", role=Role.admin, disabled=False
    )
    assert upload(client, kb="missing").status_code == 404
    for name, data in [
        ("../bad.txt", b"x"),
        ("a\\bad.txt", b"x"),
        ("a.pdf", b"x"),
        ("a.txt", b"\xff"),
        ("a.txt", b""),
        ("a.txt", b"\x00"),
    ]:
        assert upload(client, name, data).status_code == 400
    assert upload(client, data=b"x" * (2 * 1024 * 1024 + 1)).status_code == 413
    with Session(engine) as session:
        assert session.scalar(select(KnowledgeSource)) is None


def test_parse_and_chunk_failures_roll_back(setup, monkeypatch):
    client, engine, _ = setup
    import backend.app.services.knowledge_ingest as ingest

    def fail(*args, **kwargs):
        raise RuntimeError("private details")

    monkeypatch.setattr(ingest, "create_source_chunks", fail)
    response = upload(client)
    assert response.status_code == 500
    assert "private details" not in response.text
    with Session(engine) as session:
        assert session.scalar(select(KnowledgeSource)) is None
        assert session.scalar(select(KnowledgeChunk)) is None
