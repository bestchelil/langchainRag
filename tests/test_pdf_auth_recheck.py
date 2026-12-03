"""PDF import rechecks administrator authorization after the parser returns."""

import hashlib
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.app.api import knowledge_bases as api
from backend.app.config import get_settings
from backend.app.services.weknora_reader import ParsedDocument
from backend.db.knowledge_models import KnowledgeBase, KnowledgeChunk, KnowledgeSource
from backend.db.models import Role, User


def test_revocation_during_parse_prevents_persistence(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    for table in (KnowledgeBase.__table__, KnowledgeSource.__table__, KnowledgeChunk.__table__):
        table.create(engine)
    with Session(engine) as session:
        session.add(KnowledgeBase(id="kb", name="test", created_by="admin"))
        session.commit()
    app = FastAPI()
    app.include_router(api.router)
    state = {"role": Role.admin}
    settings = SimpleNamespace(
        isolated_pdf_import_enabled=True, isolated_pdf_proto_dir="trusted",
        isolated_pdf_grpc_address="localhost:50051", isolated_pdf_grpc_token="",
        isolated_pdf_grpc_tls=False, isolated_pdf_grpc_timeout=2, isolated_pdf_max_bytes=1024,
    )
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[api.oauth2_scheme] = lambda: "test-token"
    monkeypatch.setattr(api, "get_session_factory", lambda: lambda: Session(engine))
    monkeypatch.setattr(api, "get_current_user", lambda token, session: User(
        id="admin", username="admin", role=state["role"], disabled=False,
    ))
    grpc_adapter = api.parse_pdf_upload.__globals__["weknora_grpc"]
    monkeypatch.setattr(grpc_adapter, "load_protocol", lambda p: None)

    def parse(address, content, **kwargs):
        state["role"] = Role.viewer
        return ParsedDocument("text", {}, (), (), hashlib.sha256(content).hexdigest())

    monkeypatch.setattr(api.parse_pdf_upload.__globals__["weknora_grpc"], "parse_bytes", parse)
    with TestClient(app) as client:
        response = client.post("/knowledge-bases/kb/sources/pdf", files={
            "file": ("sample.pdf", b"%PDF-1.4 sample", "application/pdf"),
        })
        assert response.status_code == 403
    with Session(engine) as session:
        assert session.scalar(select(KnowledgeSource.id)) is None
        assert session.scalar(select(KnowledgeChunk.id)) is None
    engine.dispose()
