"""Tests for Phase 2 two-stage ingestion, incremental vectorization, async worker & retry."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from backend.app.config import get_settings as app_get_settings
from backend.app.services import kb_pipeline
from backend.app.services.knowledge_embedding import KnowledgeEmbeddingError
from backend.app.services.knowledge_vector import search_knowledge_base
from backend.db.knowledge_models import KnowledgeSource
from backend.db.models import Role
from backend.docparser import ParsedDocument, ParsedImage, RemoteParserError, SourceSpan
from tests.conftest import make_test_settings


class FakeEmbeddings:
    def __init__(self, *, dim: int = 4, fail: bool = False) -> None:
        self.dim = dim
        self.fail = fail
        self.calls: list[list[str]] = []

    def embed_documents(self, texts: Sequence[str]) -> Sequence[Sequence[float]]:
        self.calls.append(list(texts))
        if self.fail:
            raise KnowledgeEmbeddingError("simulated embedding timeout")
        return [[1.0] + [0.0] * (self.dim - 1) for _ in texts]

    def embed_query(self, text: str) -> Sequence[float]:
        return [1.0] + [0.0] * (self.dim - 1)


class FakeVectorStore:
    def __init__(self, *, fail_delete_with: Exception | None = None) -> None:
        self.collection_created = False
        self.records: dict[str, dict[str, Any]] = {}
        self.search_filters: list[dict[str, str | int]] = []
        self.deleted_sources: list[tuple[str, str]] = []
        self.kept_generations: list[tuple[str, int]] = []
        self.fail_delete_with = fail_delete_with

    def ensure_collection(self) -> None:
        self.collection_created = True

    def upsert(self, *, records: Sequence[dict]) -> None:
        assert self.collection_created or self.records is not None
        for rec in records:
            self.records[str(rec["id"])] = dict(rec)

    def search(
        self,
        *,
        vector: Sequence[float],
        top_k: int,
        filters: Mapping[str, str | int],
    ) -> Sequence[dict]:
        self.search_filters.append(dict(filters))
        hits: list[dict] = []
        for rec in self.records.values():
            if all(rec.get(k) == v for k, v in filters.items()):
                hits.append({**rec, "score": 0.95})
        return hits[:top_k]

    def delete_source_vectors(self, *, knowledge_base_id: str, source_id: str) -> None:
        if self.fail_delete_with is not None:
            raise self.fail_delete_with
        self.deleted_sources.append((knowledge_base_id, source_id))
        victim_ids = [
            rid
            for rid, rec in self.records.items()
            if rec.get("knowledge_base_id") == knowledge_base_id
            and rec.get("source_id") == source_id
        ]
        for rid in victim_ids:
            self.records.pop(rid, None)

    def delete_stale_generations(self, *, knowledge_base_id: str, keep_generation: int) -> None:
        self.kept_generations.append((knowledge_base_id, keep_generation))
        victim_ids = [
            rid
            for rid, rec in self.records.items()
            if rec.get("knowledge_base_id") == knowledge_base_id
            and int(rec.get("generation", 1)) != keep_generation
        ]
        for rid in victim_ids:
            self.records.pop(rid, None)


def _patch_vector_services(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    *,
    embeddings: FakeEmbeddings,
    store: FakeVectorStore,
    asset_dir: Path,
) -> Any:
    test_settings = make_test_settings(
        kb_asset_dir=asset_dir,
        docreader_engine="local",
        embedding_base_url="http://fake-embed.local/v1",
        embedding_api_key="fake-key",
        embedding_model="fake-embed-v1",
        embedding_dim=embeddings.dim,
        isolated_milvus_uri="http://fake-milvus:19530",
        isolated_milvus_collection="kb_test_col",
    )
    monkeypatch.setattr("backend.app.config.get_settings", lambda: test_settings)
    monkeypatch.setattr("backend.app.services.kb_pipeline.get_settings", lambda: test_settings)
    monkeypatch.setattr(kb_pipeline, "build_kb_embeddings", lambda _s: embeddings)
    monkeypatch.setattr(kb_pipeline, "build_kb_vector_backend", lambda _s: store)
    client.app.dependency_overrides[app_get_settings] = lambda: test_settings  # type: ignore[attr-defined]
    return test_settings


def test_sync_upload_incremental_indexing_generation_filter_and_assets(
    client: TestClient,
    db_session: Session,
    user_factory,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    embeddings = FakeEmbeddings(dim=4)
    store = FakeVectorStore()
    _patch_vector_services(
        client, monkeypatch, embeddings=embeddings, store=store, asset_dir=tmp_path / "assets"
    )

    # Mock parse_document to emit one markdown page + one image for asset URL checks
    fake_png = b"\x89PNG\r\n\x1a\n" + b"0" * 16

    def _fake_parse(content: bytes, *, filename: str, config=None) -> ParsedDocument:
        text = content.decode("utf-8")
        md = f"# {filename}\n\n{text}\n\n![示意图](img/fig1.png)"
        return ParsedDocument(
            markdown=md,
            metadata={"engine": "local-test"},
            sources=(SourceSpan(start=0, end=len(md), locator_json='{"page": 1}'),),
            images=(
                ParsedImage(
                    filename="fig1.png",
                    original_ref="img/fig1.png",
                    mime_type="image/png",
                    storage_key="",
                    data=fake_png,
                ),
            ),
        )

    monkeypatch.setattr("backend.app.services.ingestion.pipeline.parse_document", _fake_parse)

    _, headers = user_factory("uploader_inc", role=Role.uploader)
    kb_resp = client.post("/api/knowledge-bases", json={"name": "增量入库库"}, headers=headers)
    assert kb_resp.status_code == 201
    kb_id = kb_resp.json()["id"]

    # 1. Upload Document A
    resp_a = client.post(
        f"/api/knowledge-bases/{kb_id}/sources/upload",
        files={"file": ("doc_a.txt", "文档A独特关键词 AlphaContent".encode(), "text/plain")},
        headers=headers,
    )
    assert resp_a.status_code == 201
    body_a = resp_a.json()
    assert body_a["status"] == "ready"
    assert body_a["indexed_count"] == body_a["child_count"] >= 1
    assert body_a["image_count"] == 1
    assert body_a["parser_engine"] == "local-test"
    assert len(embeddings.calls) == 1
    assert all("AlphaContent" in t for t in embeddings.calls[0])

    # Verify stored asset is accessible with KB auth and path traversal is blocked
    asset_ok = client.get(
        f"/api/knowledge-bases/{kb_id}/assets/{body_a['id']}/0000_fig1.png",
        headers=headers,
    )
    assert asset_ok.status_code == 200
    assert asset_ok.content == fake_png

    asset_bad = client.get(
        f"/api/knowledge-bases/{kb_id}/assets/{body_a['id']}/raw.txt",
        headers=headers,
    )
    assert asset_bad.status_code == 200  # inside source_dir
    asset_traversal = client.get(
        f"/api/knowledge-bases/{kb_id}/assets/{body_a['id']}/..%5Csecret.txt",
        headers=headers,
    )
    assert asset_traversal.status_code in {400, 404}

    # 2. Upload Document B -> MUST embed ONLY B's chunks, NEVER A!
    resp_b = client.post(
        f"/api/knowledge-bases/{kb_id}/sources/upload",
        files={"file": ("doc_b.txt", "文档B独特关键词 BetaContent".encode(), "text/plain")},
        headers=headers,
    )
    assert resp_b.status_code == 201
    assert resp_b.json()["status"] == "ready"
    assert len(embeddings.calls) == 2
    assert all("BetaContent" in t for t in embeddings.calls[1])
    assert not any("AlphaContent" in t for t in embeddings.calls[1])

    # 3. Search at active_generation == 1 MUST still enforce filters["generation"] == 1
    hits = search_knowledge_base(
        db_session,
        knowledge_base_id=kb_id,
        query="AlphaContent",
        embeddings=embeddings,
        backend=store,
        dimension=4,
        embedding_model_id="fake-embed-v1",
    )
    assert hits
    assert store.search_filters[-1]["generation"] == 1


def test_async_upload_queue_failure_and_worker_retry_flow(
    client: TestClient,
    db_session: Session,
    user_factory,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    embeddings = FakeEmbeddings(dim=4)
    store = FakeVectorStore()
    _patch_vector_services(
        client, monkeypatch, embeddings=embeddings, store=store, asset_dir=tmp_path / "assets"
    )

    enqueued: list[tuple[str, str]] = []

    def _fake_delay(kb_id: str, src_id: str, *_args) -> None:
        enqueued.append((kb_id, src_id))

    monkeypatch.setattr(kb_pipeline.process_kb_source_task, "delay", _fake_delay)

    _, headers = user_factory("async_owner", role=Role.uploader)
    kb_id = client.post(
        "/api/knowledge-bases", json={"name": "异步队列库"}, headers=headers
    ).json()["id"]

    # Async upload stops at pending
    up = client.post(
        f"/api/knowledge-bases/{kb_id}/sources/upload?async_process=true",
        files={"file": ("notes.txt", "异步入库正文测试内容".encode(), "text/plain")},
        headers=headers,
    )
    assert up.status_code == 201
    assert up.json()["status"] == "pending"
    source_id = up.json()["id"]
    assert enqueued == [(kb_id, source_id)]

    # Run Celery worker body using test DB session factory
    engine = db_session.get_bind()
    TestSessionLocal = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(kb_pipeline, "get_session_factory", lambda: TestSessionLocal)
    res = kb_pipeline.process_kb_source_task(kb_id, source_id)
    assert res["status"] == "ready"

    detail = client.get(f"/api/knowledge-bases/{kb_id}/sources/{source_id}", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["status"] == "ready"
    assert detail.json()["indexed_chunk_count"] >= 1

    # Broker down during async upload -> failed_stage="queue" and 503
    def _broken_delay(*_args) -> None:
        raise ConnectionError("redis unreachable")

    monkeypatch.setattr(kb_pipeline.process_kb_source_task, "delay", _broken_delay)
    broken_up = client.post(
        f"/api/knowledge-bases/{kb_id}/sources/upload?async_process=true",
        files={"file": ("queue_down.txt", "队列故障测试文档".encode(), "text/plain")},
        headers=headers,
    )
    assert broken_up.status_code == 503
    rows = client.get(
        f"/api/knowledge-bases/{kb_id}/sources?include_meta=true", headers=headers
    ).json()
    failed_row = next(r for r in rows if r["filename"] == "queue_down.txt")
    assert failed_row["status"] == "failed"
    assert failed_row["failed_stage"] == "queue"


def test_indexing_failure_retry_skips_reparse_and_missing_raw_returns_422(
    client: TestClient,
    db_session: Session,
    user_factory,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    embeddings = FakeEmbeddings(dim=4, fail=True)
    store = FakeVectorStore()
    _patch_vector_services(
        client, monkeypatch, embeddings=embeddings, store=store, asset_dir=tmp_path / "assets"
    )

    _, headers = user_factory("retry_owner", role=Role.uploader)
    kb_id = client.post(
        "/api/knowledge-bases", json={"name": "重试恢复库"}, headers=headers
    ).json()["id"]

    # Sync upload fails during indexing -> 502, DB records failed_stage="indexing"
    fail_up = client.post(
        f"/api/knowledge-bases/{kb_id}/sources/upload",
        files={"file": ("retry.txt", "向量阶段失败后的重试文本。".encode(), "text/plain")},
        headers=headers,
    )
    assert fail_up.status_code == 502

    sources = client.get(
        f"/api/knowledge-bases/{kb_id}/sources?include_meta=true", headers=headers
    ).json()
    assert len(sources) == 1
    src_id = sources[0]["id"]
    assert sources[0]["status"] == "failed"
    assert sources[0]["failed_stage"] == "indexing"
    assert sources[0]["child_count"] >= 1

    # Fix embeddings and verify retry resumes from chunked without re-parsing
    embeddings.fail = False
    reparse_called = False

    def _forbid_reparse(*_args, **_kwargs):
        nonlocal reparse_called
        reparse_called = True
        raise AssertionError("should not reparse when resuming from indexing")

    monkeypatch.setattr(kb_pipeline, "parse_and_chunk_staged_source", _forbid_reparse)
    retry_ok = client.post(
        f"/api/knowledge-bases/{kb_id}/sources/{src_id}/retry",
        headers=headers,
    )
    assert retry_ok.status_code == 200
    assert retry_ok.json()["status"] == "ready"
    assert retry_ok.json()["failed_stage"] is None
    assert retry_ok.json()["indexed_chunk_count"] >= 1
    assert not reparse_called

    # Simulate parsing failure with missing raw file -> retry returns 422
    src_row = db_session.get(KnowledgeSource, src_id)
    assert src_row is not None
    src_row.status = "failed"
    src_row.failed_stage = "parsing"
    db_session.commit()
    raw_file = tmp_path / "assets" / kb_id / src_id / (src_row.raw_asset_name or "raw.txt")
    raw_file.unlink(missing_ok=True)

    missing_raw = client.post(
        f"/api/knowledge-bases/{kb_id}/sources/{src_id}/retry",
        headers=headers,
    )
    assert missing_raw.status_code == 422


def test_celery_worker_distinguishes_unrecoverable_vs_recoverable_errors(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    engine = db_session.get_bind()
    TestSessionLocal = sessionmaker(bind=engine, expire_on_commit=False)
    settings = make_test_settings(kb_asset_dir=tmp_path / "assets")
    monkeypatch.setattr(kb_pipeline, "get_settings", lambda: settings)
    monkeypatch.setattr(kb_pipeline, "get_session_factory", lambda: TestSessionLocal)

    src = KnowledgeSource(
        knowledge_base_id="missing-kb-check",
        filename="bad.pdf",
        source_sha256="a" * 64,
        artifact_path="kb:test/a",
        status="pending",
    )
    # Create valid KB first so FK holds
    from backend.db.knowledge_models import KnowledgeBase

    kb = KnowledgeBase(name="Celery错误分类", created_by="u1")
    db_session.add(kb)
    db_session.flush()
    src.knowledge_base_id = kb.id
    db_session.add(src)
    db_session.commit()

    # 1. Missing raw file (unrecoverable FileNotFoundError) -> permanent failed, no retry
    with pytest.raises(FileNotFoundError):
        kb_pipeline.process_kb_source_task(kb.id, src.id)
    db_session.expire_all()
    refreshed = db_session.get(KnowledgeSource, src.id)
    assert refreshed is not None
    assert refreshed.status == "failed"
    assert refreshed.failed_stage == "parsing"

    # 2. Recoverable RemoteParserError -> invokes self.retry
    class _RetryCalled(RuntimeError):
        pass

    def _raise_remote(*_args, **_kwargs):
        raise kb_pipeline.PipelineStageError("parsing", RemoteParserError("docreader timeout"))

    def _fake_retry(*, exc, countdown):
        raise _RetryCalled(f"retry in {countdown}s: {exc}")

    refreshed.status = "pending"
    refreshed.failed_stage = None
    db_session.commit()
    monkeypatch.setattr(kb_pipeline, "run_kb_source_pipeline", _raise_remote)
    monkeypatch.setattr(kb_pipeline.process_kb_source_task, "retry", _fake_retry, raising=False)

    with pytest.raises(_RetryCalled):
        kb_pipeline.process_kb_source_task(kb.id, src.id)
