import hashlib
import threading
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.app.api import knowledge_bases as api
from backend.app.api.knowledge_bases import router
from backend.app.config import get_settings
from backend.app.security import get_current_user
from backend.app.services import knowledge_ingest as ingest
from backend.app.services.weknora_reader import ParsedDocument, ParseResponseError
from backend.db.knowledge_models import KnowledgeBase, KnowledgeChunk, KnowledgeSource
from backend.db.models import Role, User
from backend.db.session import get_db


@pytest.fixture
def setup(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    for table in (KnowledgeBase.__table__, KnowledgeSource.__table__, KnowledgeChunk.__table__):
        table.create(engine)
    with Session(engine) as s:
        s.add(KnowledgeBase(id="a", name="A", created_by="admin"))
        s.commit()
    app = FastAPI()
    app.include_router(router)

    def db():
        with Session(engine) as s:
            yield s

    settings = SimpleNamespace(
        isolated_pdf_import_enabled=True,
        isolated_pdf_proto_dir="trusted",
        isolated_pdf_grpc_address="localhost:50051",
        isolated_pdf_grpc_token="",
        isolated_pdf_grpc_tls=False,
        isolated_pdf_grpc_timeout=2,
        isolated_pdf_max_bytes=100,
    )
    app.dependency_overrides[get_db] = db
    monkeypatch.setattr(api, "get_session_factory", lambda: lambda: Session(engine))

    def authorize():
        user = app.dependency_overrides[get_current_user]()
        if user.role != Role.admin:
            from fastapi import HTTPException

            raise HTTPException(status_code=403, detail="权限不足")
        return "test-token", user.id

    app.dependency_overrides[api.authorize_pdf_import] = authorize
    monkeypatch.setattr(api, "get_current_user", lambda token, session: (
        app.dependency_overrides[get_current_user]()
    ))
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_current_user] = lambda: User(
        id="admin", username="admin", role=Role.admin, disabled=False
    )
    monkeypatch.setattr(ingest.weknora_grpc, "load_protocol", lambda path: object())

    def parse(address, content, **kwargs):
        return ParsedDocument(
            "parsed isolated PDF", {}, (), (), hashlib.sha256(content).hexdigest()
        )

    monkeypatch.setattr(ingest.weknora_grpc, "parse_bytes", parse)
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client, engine, app, settings
    engine.dispose()


def upload(client, filename="test.pdf", data=b"%PDF-1.4 test", kb="a"):
    return client.post(
        f"/knowledge-bases/{kb}/sources/pdf", files={"file": (filename, data, "application/pdf")}
    )


def counts(engine):
    with Session(engine) as s:
        return len(s.scalars(select(KnowledgeSource)).all()), len(
            s.scalars(select(KnowledgeChunk)).all()
        )


def test_parser_has_no_checked_out_connection_and_db_stays_on_one_thread(setup, monkeypatch):
    client, engine, _, _ = setup
    checked_out = set()
    sql_threads = set()

    def checkout(dbapi_connection, record, proxy):
        checked_out.add(id(record))

    def checkin(dbapi_connection, record):
        checked_out.discard(id(record))

    def before_execute(conn, cursor, statement, parameters, context, executemany):
        sql_threads.add(threading.get_ident())

    def parse(address, content, **kwargs):
        assert not checked_out
        return ParsedDocument("text", {}, (), (), hashlib.sha256(content).hexdigest())

    event.listen(engine, "checkout", checkout)
    event.listen(engine, "checkin", checkin)
    event.listen(engine, "before_cursor_execute", before_execute)
    monkeypatch.setattr(ingest.weknora_grpc, "parse_bytes", parse)
    try:
        assert upload(client).status_code == 201
        assert len(sql_threads) == 1
        assert not checked_out
    finally:
        event.remove(engine, "checkout", checkout)
        event.remove(engine, "checkin", checkin)
        event.remove(engine, "before_cursor_execute", before_execute)


def test_real_pdf_authorization_releases_session_before_parser(setup, monkeypatch):
    client, engine, app, _ = setup
    app.dependency_overrides.pop(api.authorize_pdf_import)
    app.dependency_overrides[api.oauth2_scheme] = lambda: "token"
    checked_out = set()

    def checkout(dbapi_connection, record, proxy):
        checked_out.add(id(record))

    def checkin(dbapi_connection, record):
        checked_out.discard(id(record))

    def authenticate(token, session):
        assert token == "token"
        session.get(KnowledgeBase, "a")
        assert checked_out
        return User(id="admin", username="admin", role=Role.admin, disabled=False)

    def parse(address, content, **kwargs):
        assert not checked_out
        return ParsedDocument("text", {}, (), (), hashlib.sha256(content).hexdigest())

    event.listen(engine, "checkout", checkout)
    event.listen(engine, "checkin", checkin)
    monkeypatch.setattr(api, "get_current_user", authenticate)
    monkeypatch.setattr(ingest.weknora_grpc, "parse_bytes", parse)
    try:
        assert upload(client).status_code == 201
        assert not checked_out
    finally:
        event.remove(engine, "checkout", checkout)
        event.remove(engine, "checkin", checkin)


def test_import_and_duplicate(setup):
    client, engine, _, _ = setup
    response = upload(client)
    assert response.status_code == 201
    source = response.json()["id"]
    assert (
        client.get(f"/knowledge-bases/a/sources/{source}/chunks").json()[0]["content"]
        == "parsed isolated PDF"
    )
    assert upload(client).status_code in (400, 409)
    assert counts(engine) == (1, 1)


def test_role_opt_in_and_bounds(setup):
    client, engine, app, settings = setup
    for role in (Role.viewer, Role.uploader):
        app.dependency_overrides[get_current_user] = lambda role=role: User(
            id="u", username="u", role=role, disabled=False
        )
        assert upload(client).status_code == 403
    app.dependency_overrides[get_current_user] = lambda: User(
        id="admin", username="admin", role=Role.admin, disabled=False
    )
    settings.isolated_pdf_import_enabled = False
    assert upload(client).status_code == 404
    settings.isolated_pdf_import_enabled = True
    settings.isolated_pdf_proto_dir = ""
    assert upload(client).status_code == 503
    settings.isolated_pdf_proto_dir = "trusted"
    assert upload(client, kb="missing").status_code == 404
    for name, data in [
        ("bad.txt", b"%PDF-x"),
        ("../bad.pdf", b"%PDF-x"),
        ("a.pdf", b"not pdf"),
        ("a.pdf", b""),
    ]:
        assert upload(client, name, data).status_code == 400
    assert upload(client, data=b"%PDF-" + b"x" * 100).status_code == 413
    assert counts(engine) == (0, 0)


def test_provenance_and_errors_rollback(setup, monkeypatch):
    client, engine, _, _ = setup
    monkeypatch.setattr(
        ingest.weknora_grpc,
        "parse_bytes",
        lambda *a, **k: ParsedDocument("text", {}, (), (), "wrong"),
    )
    assert upload(client).status_code == 400

    def fail(*args, **kwargs):
        raise RuntimeError("secret internal detail")

    def malformed(*args, **kwargs):
        raise ParseResponseError("internal parser details")

    monkeypatch.setattr(ingest.weknora_grpc, "parse_bytes", malformed)
    response = upload(client)
    assert response.status_code == 502 and "internal" not in response.text
    monkeypatch.setattr(ingest.weknora_grpc, "parse_bytes", fail)
    response = upload(client)
    assert response.status_code == 502 and "secret" not in response.text
    monkeypatch.setattr(
        ingest.weknora_grpc,
        "parse_bytes",
        lambda a, content, **k: ParsedDocument(
            "text", {}, (), (), hashlib.sha256(content).hexdigest()
        ),
    )
    monkeypatch.setattr(ingest, "create_source_chunks", fail)
    response = upload(client)
    assert response.status_code == 500 and "secret" not in response.text
    assert counts(engine) == (0, 0)
