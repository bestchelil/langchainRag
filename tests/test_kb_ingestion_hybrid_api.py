"""Milestone 1 tests: protected splitter, assets serving, hybrid BM25+rerank, CAS reindex."""

from __future__ import annotations

import hashlib
from types import SimpleNamespace
from typing import Any, cast

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Table, create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.app.agent.tools import build_kb_tools
from backend.app.api.knowledge_bases import router
from backend.app.config import get_settings
from backend.app.security import get_current_user
from backend.app.services.chunker import chunk_parent_child_spans
from backend.app.services.kb_pipeline import reindex_knowledge_base
from backend.app.services.knowledge_vector import index_knowledge_base, search_knowledge_base
from backend.app.services.weknora_reader import ParsedDocument, ParsedImage, SourceSpan
from backend.db.knowledge_models import (
    KbRole,
    KnowledgeBase,
    KnowledgeBaseMember,
    KnowledgeChunk,
    KnowledgeSource,
)
from backend.db.models import Role, User
from backend.db.session import get_db


def test_protected_splitter_preserves_code_tables_and_overlap_offsets():
    md = (
        "# Architecture\n\nIntro sentence one.\n\n"
        "## Protocol\n\n"
        "| Key | Value |\n| --- | --- |\n| Baud | 115200 |\n| Mode | SPI |\n\n"
        "```python\nprint('keep intact')\n```\n\n"
        "Conclusion section."
    )
    parents = chunk_parent_child_spans(
        md, parent_size=120, parent_overlap=25, child_size=80, child_overlap=15
    )
    assert len(parents) >= 2
    for p in parents:
        assert md[p.start : p.end] == p.content
        for c in p.children:
            assert md[c.start : c.end] == c.content
    all_child_text = "\n".join(c.content for p in parents for c in p.children)
    assert "| Key | Value |" in all_child_text
    assert "```python\nprint('keep intact')\n```" in all_child_text
    assert any("Architecture > Protocol" in p.heading_path for p in parents)


def test_index_skips_parent_chunks_and_hybrid_reranks(session_fixture=None):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    for tbl in (
        KnowledgeBase.__table__,
        KnowledgeBaseMember.__table__,
        KnowledgeSource.__table__,
        KnowledgeChunk.__table__,
    ):
        cast(Table, tbl).create(engine)

    class _FakeEmb:
        def embed_documents(self, texts):
            # Capture context headers included in embedding inputs.
            self.seen_docs = list(texts)
            return [[1.0, 0.0, 0.0] for _ in texts]

        def embed_query(self, text):
            return [1.0, 0.0, 0.0]

    class _FakeHybridBackend:
        def __init__(self):
            self.created = False
            self.records = []
            self.stale_calls: list[dict[str, Any]] = []

        def ensure_collection(self):
            self.created = True

        def upsert(self, *, records):
            self.records = list(records)

        def search(self, *, vector, top_k, filters):
            return [{**r, "score": 0.5} for r in self.records[:top_k]]

        def sparse_search(self, *, query_tokens, top_k, filters):
            return [{**r, "score": 2.0} for r in reversed(self.records)][:top_k]

        def delete_stale_generations(self, **kw: Any):
            self.stale_calls.append(kw)

    with Session(engine) as s:
        s.add(KnowledgeBase(id="kb1", name="KB1", created_by="u1"))
        s.add(
            KnowledgeSource(
                id="s1",
                knowledge_base_id="kb1",
                filename="guide.md",
                source_sha256="a" * 64,
                artifact_path="a",
                status="ready",
            )
        )
        s.add_all([
            KnowledgeChunk(
                id="p1",
                source_id="s1",
                sequence=0,
                start_offset=0,
                end_offset=30,
                content="Parent wrapper text",
                locators=[{"context_header": "[guide.md | Intro]"}],
                chunk_role="parent",
            ),
            KnowledgeChunk(
                id="c1",
                source_id="s1",
                sequence=1,
                start_offset=0,
                end_offset=12,
                content="Child alpha",
                locators=[{"context_header": "[guide.md | Intro]"}],
                chunk_role="child",
                parent_id="p1",
            ),
            KnowledgeChunk(
                id="c2",
                source_id="s1",
                sequence=2,
                start_offset=13,
                end_offset=25,
                content="Child beta",
                locators=[{"context_header": "[guide.md | Intro]"}],
                chunk_role="child",
                parent_id="p1",
            ),
        ])
        s.commit()

        emb = _FakeEmb()
        backend = _FakeHybridBackend()
        indexed = index_knowledge_base(
            s,
            knowledge_base_id="kb1",
            embeddings=emb,
            backend=backend,
            dimension=3,
            embedding_model_id="bge-m3",
            auto_create_collection=True,
        )
        assert indexed == 2
        assert backend.created is True
        assert {r["chunk_id"] for r in backend.records} == {"c1", "c2"}
        assert all(text.startswith("[guide.md | Intro]\n") for text in emb.seen_docs)

        settings: Any = SimpleNamespace(
            rerank_enabled=False,
            rerank_base_url="",
            rerank_api_key="",
            rerank_model="m",
            mmr_lambda=0.7,
            retrieval_rrf_k=60,
        )
        hits = search_knowledge_base(
            s,
            knowledge_base_id="kb1",
            query="Child beta",
            embeddings=emb,
            backend=backend,
            dimension=3,
            embedding_model_id="bge-m3",
            top_k=2,
            settings=settings,
            expand_parents=True,
        )
        assert len(hits) == 2
        assert all(h.parent_content == "Parent wrapper text" for h in hits)

        # Test generation CAS reindex path via kb_pipeline helper.
        import backend.app.services.kb_pipeline as kb_pipe

        monkeypatch_orig_emb = kb_pipe.build_kb_embeddings
        monkeypatch_orig_vec = kb_pipe.build_kb_vector_backend
        kb_pipe.build_kb_embeddings = lambda settings: emb  # type: ignore[assignment]
        kb_pipe.build_kb_vector_backend = lambda settings: backend  # type: ignore[assignment]
        try:
            cas_settings: Any = SimpleNamespace(
                embedding_base_url="http://e.invalid",
                embedding_api_key="k",
                embedding_model="bge-m3",
                embedding_dim=3,
                isolated_milvus_uri="http://m.invalid",
                isolated_milvus_collection="col",
            )
            res_reindex = reindex_knowledge_base(s, knowledge_base_id="kb1", settings=cas_settings)
            assert res_reindex == {"generation": 2, "indexed_count": 2}
            assert backend.stale_calls == [{"knowledge_base_id": "kb1", "keep_generation": 2}]
        finally:
            kb_pipe.build_kb_embeddings = monkeypatch_orig_emb
            kb_pipe.build_kb_vector_backend = monkeypatch_orig_vec

    engine.dispose()


def test_unified_upload_assets_rbac_and_delete(tmp_path, monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    for tbl in (
        KnowledgeBase.__table__,
        KnowledgeBaseMember.__table__,
        KnowledgeSource.__table__,
        KnowledgeChunk.__table__,
    ):
        cast(Table, tbl).create(engine)

    with Session(engine) as s:
        s.add(KnowledgeBase(id="kb1", name="KB1", created_by="owner-1"))
        s.add(KnowledgeBaseMember(knowledge_base_id="kb1", user_id="editor-1", role=KbRole.editor))
        s.add(KnowledgeBaseMember(knowledge_base_id="kb1", user_id="viewer-1", role=KbRole.viewer))
        s.commit()

    parsed = ParsedDocument(
        markdown="# Spec\n\n![board](img0.png)\n\nGPIO specs.",
        metadata={"engine": "builtin"},
        sources=(SourceSpan(start=0, end=42, locator_json='{"type":"pdf","page":1}'),),
        images=(
            ParsedImage(
                filename="board.png",
                original_ref="img0.png",
                mime_type="image/png",
                storage_key="",
                data=b"\x89PNG\r\n\x1a\nfake",
            ),
        ),
        source_sha256=hashlib.sha256(b"pdf-payload").hexdigest(),
    )
    monkeypatch.setattr(
        "backend.app.services.ingestion.pipeline.parse_document_bytes",
        lambda *args, **kwargs: parsed,
    )

    app = FastAPI()
    app.include_router(router, prefix="/api")

    def get_db_override():
        with Session(engine) as s:
            yield s

    settings: Any = SimpleNamespace(
        kb_asset_dir=tmp_path / "assets",
        kb_max_upload_bytes=10 * 1024 * 1024,
        parent_chunk_size=1200,
        parent_chunk_overlap=0,
        child_chunk_size=250,
        child_chunk_overlap=50,
        embedding_base_url="",
        embedding_api_key="",
        embedding_model="m",
        embedding_dim=3,
        isolated_milvus_uri="",
        isolated_milvus_collection="",
        docreader_address="",
        docreader_proto_dir="",
        docreader_engine="builtin",
        kb_vlm_enabled=False,
    )
    current = {"user": User(id="viewer-1", username="v", role=Role.viewer, disabled=False)}
    app.dependency_overrides[get_db] = get_db_override
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_current_user] = lambda: current["user"]

    client = TestClient(app)

    # Viewer cannot upload, editor can upload.
    deny = client.post(
        "/api/knowledge-bases/kb1/sources/upload",
        files={"file": ("spec.md", b"pdf-payload", "text/markdown")},
    )
    assert deny.status_code == 403

    current["user"] = User(id="editor-1", username="e", role=Role.uploader, disabled=False)
    up = client.post(
        "/api/knowledge-bases/kb1/sources/upload",
        files={"file": ("spec.md", b"pdf-payload", "text/markdown")},
    )
    assert up.status_code == 201
    source_id = up.json()["id"]
    assert up.json()["image_count"] == 1

    # Viewer can read source list, chunks, and uploaded image asset.
    current["user"] = User(id="viewer-1", username="v", role=Role.viewer, disabled=False)
    asset_resp = client.get(f"/api/knowledge-bases/kb1/assets/{source_id}/0000_board.png")
    assert asset_resp.status_code == 200
    assert asset_resp.content.startswith(b"\x89PNG")
    assert asset_resp.headers.get("x-content-type-options") == "nosniff"

    # ReAct kb_search tool works via SQL fallback with source scoping.
    with Session(engine) as s:
        kb_tools = build_kb_tools(s, knowledge_base_ids=["kb1"], settings=settings)
        tools = {t.name: t for t in kb_tools}
        found = tools["kb_search"].fn(query="GPIO")
        assert len(found["hits"]) >= 1

    # Viewer cannot delete; editor deletes source, chunks, and assets cleanly.
    assert client.delete(f"/api/knowledge-bases/kb1/sources/{source_id}").status_code == 403
    current["user"] = User(id="editor-1", username="e", role=Role.uploader, disabled=False)
    deleted = client.delete(f"/api/knowledge-bases/kb1/sources/{source_id}")
    assert deleted.status_code == 200
    assert deleted.json()["deleted"] is True
    asset_gone = client.get(f"/api/knowledge-bases/kb1/assets/{source_id}/0000_board.png")
    assert asset_gone.status_code == 404

    client.close()
    engine.dispose()
