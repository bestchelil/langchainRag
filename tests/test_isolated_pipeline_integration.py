import hashlib

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.app.api.knowledge_bases import router
from backend.app.security import get_current_user
from backend.app.services.knowledge_chunks import create_source_chunks
from backend.app.services.knowledge_ingest import ingest_validated_snapshot
from backend.app.services.knowledge_isolation import validate_snapshot
from backend.app.services.knowledge_source_import import register_source
from backend.app.services.parse_artifacts import save_parse_artifact
from backend.app.services.weknora_reader import ParsedDocument
from backend.db.knowledge_models import (
    KnowledgeBase,
    KnowledgeBaseMember,
    KnowledgeChunk,
    KnowledgeSource,
)
from backend.db.models import DocumentChunk, Role, TechnicalDocument, User
from backend.db.session import get_db


@pytest.fixture
def isolated_app():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    for model in (
        KnowledgeBase,
        KnowledgeBaseMember,
        KnowledgeSource,
        KnowledgeChunk,
        TechnicalDocument,
        DocumentChunk,
    ):
        model.__table__.create(engine)
    app = FastAPI()
    app.include_router(router)

    def get_session():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_db] = get_session
    app.dependency_overrides[get_current_user] = lambda: User(
        id="admin", username="admin", role=Role.admin, disabled=False,
    )
    with TestClient(app) as client:
        yield app, client, engine
    engine.dispose()


def test_artifact_to_admin_inspection_and_rollback_on_mismatch(tmp_path, isolated_app):
    app, client, engine = isolated_app
    response = client.post("/knowledge-bases", json={"name": "isolated"})
    assert response.status_code == 201
    kb_id = response.json()["id"]
    digest = hashlib.sha256(b"mock source bytes").hexdigest()
    markdown = "中文😀 GPIO 10%_A and more content"
    parsed = ParsedDocument(markdown, {}, (), (), digest)
    run = save_parse_artifact(tmp_path, parsed, engine="mock")
    snapshot = validate_snapshot(tmp_path, run.name)
    assert snapshot.markdown == markdown
    assert snapshot.source_sha256 == digest
    assert snapshot.engine == "mock"

    with Session(engine) as session:
        source = ingest_validated_snapshot(session, knowledge_base_id=kb_id,
                                           filename="mock.pdf", source_sha256=digest,
                                           snapshot=snapshot, chunk_size=12)
        source_id = source.id
        session.commit()

    sources = client.get(f"/knowledge-bases/{kb_id}/sources")
    assert sources.status_code == 200
    assert sources.json() == [{"id": source_id, "filename": "mock.pdf"}]
    chunks_response = client.get(f"/knowledge-bases/{kb_id}/sources/{source_id}/chunks")
    assert chunks_response.status_code == 200
    chunks = chunks_response.json()
    assert "".join(chunk["content"] for chunk in chunks) == markdown
    for index, chunk in enumerate(chunks):
        assert chunk["sequence"] == index
        assert markdown[chunk["start_offset"]:chunk["end_offset"]] == chunk["content"]
    search = client.get(f"/knowledge-bases/{kb_id}/search-literal", params={"q": "GPIO"})
    assert search.status_code == 200
    assert [row["source_id"] for row in search.json()] == [source_id]
    assert search.json()[0]["chunk_id"] in {chunk["id"] for chunk in chunks}

    # Register another source, then fail chunk validation after its row was flushed.
    other_digest = hashlib.sha256(b"other source bytes").hexdigest()
    other = ParsedDocument("second document", {}, (), (), other_digest)
    other_run = save_parse_artifact(tmp_path, other, engine="mock")
    other_snapshot = validate_snapshot(tmp_path, other_run.name)
    with Session(engine) as session:
        pending = register_source(session, knowledge_base_id=kb_id, filename="other.pdf",
                                  source_sha256=other_digest, snapshot_id=other_run.name,
                                  snapshot=other_snapshot)
        pending_id = pending.id
        mismatched = ParsedDocument("changed document", {}, (), (), other_digest)
        with pytest.raises(ValueError, match="does not match"):
            create_source_chunks(session, knowledge_base_id=kb_id, source_id=pending_id,
                                 parsed=mismatched, snapshot=other_snapshot)
        session.rollback()
    with Session(engine) as session:
        assert session.get(KnowledgeSource, pending_id) is None
        assert session.scalar(select(KnowledgeChunk.id).where(
            KnowledgeChunk.source_id == pending_id)) is None
        assert session.scalar(select(TechnicalDocument.id)) is None
        assert session.scalar(select(DocumentChunk.id)) is None
    assert client.get(f"/knowledge-bases/{kb_id}/sources").json() == sources.json()

    app.dependency_overrides[get_current_user] = lambda: User(
        id="viewer", username="viewer", role=Role.viewer, disabled=False,
    )
    list_res = client.get("/knowledge-bases")
    assert list_res.status_code == 200
    assert list_res.json() == []
    for path in (f"/knowledge-bases/{kb_id}/sources",
                 f"/knowledge-bases/{kb_id}/sources/{source_id}/chunks",
                 f"/knowledge-bases/{kb_id}/search-literal?q=GPIO"):
        assert client.get(path).status_code == 403
