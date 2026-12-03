"""Offline end-to-end coverage for TXT ingestion, wiki generation, and review."""

import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.app.api import knowledge_bases, wiki_pages
from backend.app.api.wiki_pages import authorize_wiki_generation
from backend.app.security import get_current_user
from backend.db.knowledge_models import KnowledgeBase, KnowledgeChunk, KnowledgeSource
from backend.db.models import Role, User
from backend.db.session import get_db
from backend.db.wiki_models import WikiPage, WikiRevision


@pytest.fixture
def e2e(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    for model in (KnowledgeBase, KnowledgeSource, KnowledgeChunk, WikiPage, WikiRevision):
        model.__table__.create(engine)
    with Session(engine) as session:
        session.add_all(
            [
                KnowledgeBase(id="kb-a", name="Alpha", created_by="admin"),
                KnowledgeBase(id="kb-b", name="Beta", created_by="admin"),
            ]
        )
        session.commit()

    app = FastAPI()
    app.include_router(knowledge_bases.router)
    app.include_router(wiki_pages.router)

    def db():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_db] = db
    app.dependency_overrides[get_current_user] = lambda: User(
        id="admin", username="admin", role=Role.admin, disabled=False
    )
    app.dependency_overrides[authorize_wiki_generation] = lambda: ("test-token", "admin")
    monkeypatch.setattr(wiki_pages, "_reauthorize_wiki_generation", lambda auth: None)

    model_calls = []
    monkeypatch.setattr(wiki_pages, "create_model", lambda **kwargs: object())

    async def fake_invoke(model, prompt):
        model_calls.append(prompt)
        if len(model_calls) % 2 == 1:
            # Cite the actual chunk ID included in the model prompt.
            chunk_id = re.search(r"chunk_id[^\\n]*?([0-9a-f-]{36})", prompt).group(1)
            return (
                '[{"title":"Alpha topic","page_type":"concept","chunk_ids":["'
                + chunk_id
                + '"]}]',
                None,
            )
        return "Reviewed Alpha content", None

    monkeypatch.setattr(wiki_pages, "invoke_text", fake_invoke)
    with TestClient(app) as client:
        yield client, engine, model_calls
    engine.dispose()


def upload(client, kb, filename, text):
    return client.post(
        f"/knowledge-bases/{kb}/sources",
        files={"file": (filename, text.encode("utf-8"), "text/plain")},
    )


def test_txt_upload_chunks_generate_retrieve_review_and_isolate(e2e):
    client, engine, model_calls = e2e

    alpha_upload = upload(client, "kb-a", "alpha.txt", "Alpha-only evidence")
    beta_upload = upload(client, "kb-b", "beta.txt", "Beta confidential evidence")
    assert alpha_upload.status_code == 201
    assert beta_upload.status_code == 201
    alpha_source = alpha_upload.json()["id"]
    beta_source = beta_upload.json()["id"]

    # The real upload route parsed the TXT and persisted its chunk, rather than
    # this test inserting a synthetic source/chunk.
    alpha_chunks = client.get(f"/knowledge-bases/kb-a/sources/{alpha_source}/chunks")
    beta_chunks = client.get(f"/knowledge-bases/kb-b/sources/{beta_source}/chunks")
    assert alpha_chunks.status_code == beta_chunks.status_code == 200
    assert alpha_chunks.json()[0]["content"] == "Alpha-only evidence"
    assert beta_chunks.json()[0]["content"] == "Beta confidential evidence"
    assert client.get(f"/knowledge-bases/kb-b/sources/{alpha_source}/chunks").status_code == 404

    # Consent is mandatory and must prevent any model invocation.
    generate_url = "/knowledge-bases/kb-a/wiki-pages/generate"
    assert client.post(generate_url, json={"source_id": alpha_source}).status_code == 422
    assert model_calls == []

    generated = client.post(
        generate_url,
        json={"source_id": alpha_source, "confirm_model_costs": True},
    )
    assert generated.status_code == 200
    payload = generated.json()
    assert payload["status"] == "needs_review"
    assert len(payload["drafts"]) == 1
    page = payload["drafts"][0]
    page_id = page["id"]
    assert page["content"] == "Reviewed Alpha content"
    alpha_chunk_id = alpha_chunks.json()[0]["id"]
    assert page["evidence_refs"] == [
        {"chunk_id": alpha_chunk_id, "document_id": alpha_source}
    ]
    assert len(model_calls) == 2
    assert "Alpha-only evidence" in model_calls[0]
    assert "Beta confidential evidence" not in "".join(model_calls)

    # Retrieval exposes the persisted evidence and does not leak internal paths.
    retrieved = client.get(f"/knowledge-bases/kb-a/wiki-pages/{page_id}")
    assert retrieved.status_code == 200
    assert retrieved.json()["evidence_refs"] == page["evidence_refs"]
    assert client.get(f"/knowledge-bases/kb-b/wiki-pages/{page_id}").status_code == 404

    reviewed = client.put(
        f"/knowledge-bases/kb-a/wiki-pages/{page_id}",
        json={
            "expected_version": page["version"],
            "title": "Alpha reviewed",
            "content": "Human-reviewed Alpha content",
        },
    )
    assert reviewed.status_code == 200
    assert reviewed.json()["version"] == page["version"] + 1
    assert reviewed.json()["evidence_refs"] == page["evidence_refs"]
    with Session(engine) as session:
        assert session.scalar(select(WikiRevision)).content == "Reviewed Alpha content"
        assert session.scalar(select(WikiPage)).content == "Human-reviewed Alpha content"

    # A source from another KB cannot be used through this KB's generation API.
    assert client.post(
        generate_url,
        json={"source_id": beta_source, "confirm_model_costs": True},
    ).status_code == 404
    assert len(model_calls) == 2
