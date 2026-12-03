from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.app.api.knowledge_bases import router
from backend.app.config import get_settings
from backend.app.security import get_current_user
from backend.db.knowledge_models import (
    KnowledgeBase,
    KnowledgeBaseMember,
    KnowledgeChunk,
    KnowledgeSource,
)
from backend.db.models import Role, User
from backend.db.session import get_db


def make_client(role):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    KnowledgeBase.__table__.create(engine)
    KnowledgeBaseMember.__table__.create(engine)
    KnowledgeSource.__table__.create(engine)
    KnowledgeChunk.__table__.create(engine)
    app = FastAPI()
    app.include_router(router)

    def session_dependency():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_db] = session_dependency
    app.dependency_overrides[get_current_user] = lambda: User(
        id="user-1", username="user", role=role, disabled=False,
    )
    app.dependency_overrides[get_settings] = lambda: SimpleNamespace(
        embedding_base_url="",
        embedding_api_key="",
        embedding_model="model",
        embedding_dim=3,
        isolated_milvus_uri="",
        isolated_milvus_collection="",
    )
    return TestClient(app), engine


def test_admin_can_create_and_list_isolated_metadata():
    client, engine = make_client(Role.admin)
    response = client.post("/knowledge-bases", json={"name": "  测试  "})
    assert response.status_code == 201
    assert response.json()["name"] == "测试"
    assert client.get("/knowledge-bases").json() == [response.json()]
    with Session(engine) as session:
        assert session.scalar(select(KnowledgeBase)).created_by == "user-1"
        assert session.scalar(select(KnowledgeSource)) is None
    client.close()
    engine.dispose()


def test_vector_search_requires_isolated_configuration():
    client, engine = make_client(Role.admin)
    with Session(engine) as session:
        session.add(KnowledgeBase(id="kb1", name="one", created_by="admin"))
        session.commit()
    response = client.get("/knowledge-bases/kb1/search", params={"q": "text"})
    assert response.status_code == 503
    client.close()
    engine.dispose()


def test_vector_search_scopes_hits_and_rejects_cross_base(monkeypatch):
    from backend.app.api import knowledge_bases

    client, engine = make_client(Role.admin)
    client.app.dependency_overrides[get_settings] = lambda: SimpleNamespace(
        embedding_base_url="http://example.invalid", embedding_api_key="test",
        embedding_model="model", embedding_dim=3,
        isolated_milvus_uri="http://example.invalid", isolated_milvus_collection="isolated",
    )
    with Session(engine) as session:
        session.add_all([KnowledgeBase(id="kb1", name="one", created_by="admin"),
                         KnowledgeBase(id="kb2", name="two", created_by="admin")])
        session.flush()
        session.add_all([
            KnowledgeSource(id="s1", knowledge_base_id="kb1", filename="one.txt",
                            source_sha256="a" * 64, artifact_path="private"),
            KnowledgeSource(id="s2", knowledge_base_id="kb2", filename="two.txt",
                            source_sha256="b" * 64, artifact_path="private"),
        ])
        session.flush()
        session.add_all([
            KnowledgeChunk(id="c1", source_id="s1", sequence=0, start_offset=0,
                           end_offset=3, content="one", locators=[]),
            KnowledgeChunk(id="c2", source_id="s2", sequence=0, start_offset=0,
                           end_offset=3, content="two", locators=[]),
        ])
        session.commit()

    class Embeddings:
        def __init__(self, **kwargs): pass
        def embed_query(self, text): return [1.0, 0.0, 0.0]

    class Backend:
        foreign = False
        def __init__(self, **kwargs): pass
        def search(self, *, vector, top_k, filters):
            assert filters == {"knowledge_base_id": "kb1", "embedding_model_id": "model"}
            if self.foreign:
                return [{"chunk_id": "c2", "source_id": "s2", "knowledge_base_id": "kb2",
                         "embedding_model_id": "model", "content": "two", "score": 0.9}]
            return [{"chunk_id": "c1", "source_id": "s1", "knowledge_base_id": "kb1",
                     "embedding_model_id": "model", "content": "one", "score": 0.9}]

    monkeypatch.setattr(knowledge_bases, "OpenAICompatibleEmbeddings", Embeddings)
    monkeypatch.setattr(knowledge_bases, "IsolatedMilvusBackend", Backend)
    response = client.get("/knowledge-bases/kb1/search", params={"q": "one"})
    assert response.status_code == 200
    assert response.json() == [{"chunk_id": "c1", "source_id": "s1", "filename": "one.txt",
                                "sequence": 0, "score": 0.9, "content": "one"}]
    Backend.foreign = True
    response = client.get("/knowledge-bases/kb1/search", params={"q": "one"})
    assert response.status_code == 502
    assert "two" not in response.text
    client.close()
    engine.dispose()


def test_non_admin_cannot_read_or_create():
    client, engine = make_client(Role.viewer)
    with Session(engine) as session:
        session.add(KnowledgeBase(id="kb1", name="one", created_by="admin"))
        session.commit()
    assert client.post("/knowledge-bases", json={"name": "x"}).status_code == 403
    assert client.get("/knowledge-bases").json() == []
    assert client.get("/knowledge-bases/kb1/sources").status_code == 403
    assert client.get("/knowledge-bases/kb1/search-literal?q=text").status_code == 403
    assert client.get("/knowledge-bases/kb1/search?q=text").status_code == 403
    assert client.get("/knowledge-bases/kb1/sources/source1/chunks").status_code == 403
    with Session(engine) as session:
        assert len(session.scalars(select(KnowledgeBase)).all()) == 1
    client.close()
    engine.dispose()

    uploader_client, uploader_engine = make_client(Role.uploader)
    with Session(uploader_engine) as session:
        session.add(KnowledgeBase(id="kb1", name="one", created_by="admin"))
        session.commit()
    created = uploader_client.post("/knowledge-bases", json={"name": "uploader-kb"})
    assert created.status_code == 201
    assert uploader_client.get("/knowledge-bases").json() == [created.json()]
    assert uploader_client.get("/knowledge-bases/kb1/sources").status_code == 403
    own_kb_id = created.json()["id"]
    assert uploader_client.get(f"/knowledge-bases/{own_kb_id}/sources").status_code == 200
    uploader_client.close()
    uploader_engine.dispose()


def test_sources_and_chunks_are_scoped_and_do_not_expose_internal_paths():
    client, engine = make_client(Role.admin)
    with Session(engine) as session:
        session.add_all([KnowledgeBase(id="kb1", name="one", created_by="admin"),
                         KnowledgeBase(id="kb2", name="two", created_by="admin")])
        session.flush()
        session.add(KnowledgeSource(id="s1", knowledge_base_id="kb1", filename="a.pdf",
                                    source_sha256="a" * 64, artifact_path="private-path"))
        session.flush()
        session.add(KnowledgeChunk(id="c1", source_id="s1", sequence=0, start_offset=0,
                                   end_offset=4, content="text", locators=[]))
        session.commit()
    sources = client.get("/knowledge-bases/kb1/sources")
    assert sources.json() == [{"id": "s1", "filename": "a.pdf"}]
    assert client.get("/knowledge-bases/kb2/sources").json() == []
    assert client.get("/knowledge-bases/kb2/sources/s1/chunks").status_code == 404
    chunks = client.get("/knowledge-bases/kb1/sources/s1/chunks").json()
    assert chunks == [{"id": "c1", "sequence": 0, "content": "text",
                       "start_offset": 0, "end_offset": 4}]
    assert "private-path" not in str(sources.json())
    assert client.get("/knowledge-bases/kb1/sources/s1/chunks?limit=101").status_code == 422
    client.close()
    engine.dispose()


def test_literal_search_scopes_results_and_escapes_wildcards():
    client, engine = make_client(Role.admin)
    with Session(engine) as session:
        session.add_all([KnowledgeBase(id="kb1", name="one", created_by="admin"),
                         KnowledgeBase(id="kb2", name="two", created_by="admin")])
        session.flush()
        session.add_all([
            KnowledgeSource(id="s1", knowledge_base_id="kb1", filename="one.pdf",
                            source_sha256="a" * 64, artifact_path="private1"),
            KnowledgeSource(id="s2", knowledge_base_id="kb2", filename="two.pdf",
                            source_sha256="b" * 64, artifact_path="private2"),
        ])
        session.flush()
        session.add_all([
            KnowledgeChunk(id="c1", source_id="s1", sequence=0, start_offset=0,
                           end_offset=10, content="GPIO 10%_A", locators=[]),
            KnowledgeChunk(id="c2", source_id="s2", sequence=0, start_offset=0,
                           end_offset=7, content="GPIO 20", locators=[]),
        ])
        session.commit()
    result = client.get("/knowledge-bases/kb1/search-literal", params={"q": "GPIO"}).json()
    assert [row["chunk_id"] for row in result] == ["c1"]
    assert [row["chunk_id"] for row in client.get(
        "/knowledge-bases/kb1/search-literal", params={"q": "%_"},
    ).json()] == ["c1"]
    assert client.get("/knowledge-bases/kb2/search-literal", params={"q": "%_"}).json() == []
    missing = client.get("/knowledge-bases/unknown/search-literal", params={"q": "x"})
    assert missing.status_code == 404
    assert client.get("/knowledge-bases/kb1/search-literal", params={"q": " "}).status_code == 422
    client.close()
    engine.dispose()


def test_blank_name_is_rejected():
    client, engine = make_client(Role.admin)
    assert client.post("/knowledge-bases", json={"name": "  "}).status_code == 422
    client.close()
    engine.dispose()
