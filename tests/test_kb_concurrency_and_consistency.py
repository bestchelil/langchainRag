"""Tests for Phase 2 source locking, deletion consistency, reindex CAS, and migrations."""

from __future__ import annotations

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import Session

from backend.app.config import get_settings as app_get_settings
from backend.app.services import kb_pipeline
from backend.app.services.isolated_milvus import IsolatedMilvusError
from backend.app.services.kb_pipeline import SourceBusyError, source_lock
from backend.db.knowledge_models import KnowledgeChunk, KnowledgeSource
from backend.db.models import Role
from tests.conftest import make_test_settings
from tests.test_kb_ingestion_pipeline import FakeEmbeddings, FakeVectorStore


def test_source_lock_blocks_concurrent_access_and_delete_returns_409(
    client: TestClient,
    db_session: Session,
    user_factory,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    embeddings = FakeEmbeddings(dim=4)
    store = FakeVectorStore()
    test_settings = make_test_settings(
        kb_asset_dir=tmp_path / "assets",
        docreader_engine="local",
        embedding_base_url="http://fake-embed.local/v1",
        embedding_api_key="fake-key",
        embedding_model="fake-embed-v1",
        embedding_dim=4,
        isolated_milvus_uri="http://fake-milvus:19530",
        isolated_milvus_collection="kb_lock_col",
    )
    monkeypatch.setattr("backend.app.config.get_settings", lambda: test_settings)
    monkeypatch.setattr(kb_pipeline, "build_kb_embeddings", lambda _s: embeddings)
    monkeypatch.setattr(kb_pipeline, "build_kb_vector_backend", lambda _s: store)
    client.app.dependency_overrides[app_get_settings] = lambda: test_settings  # type: ignore[attr-defined]

    _, headers = user_factory("lock_owner", role=Role.uploader)
    kb_id = client.post(
        "/api/knowledge-bases", json={"name": "并发锁测试库"}, headers=headers
    ).json()["id"]

    up = client.post(
        f"/api/knowledge-bases/{kb_id}/sources/upload",
        files={"file": ("lock.txt", "并发锁测试文本内容。".encode(), "text/plain")},
        headers=headers,
    )
    assert up.status_code == 201
    src_id = up.json()["id"]

    with source_lock(db_session, src_id):
        with pytest.raises(SourceBusyError):
            with source_lock(db_session, src_id):
                pass
        conflict_resp = client.delete(
            f"/api/knowledge-bases/{kb_id}/sources/{src_id}", headers=headers
        )
        assert conflict_resp.status_code == 409

    # After lock release, lock is reusable cleanly
    with source_lock(db_session, src_id):
        assert True


def test_delete_consistency_and_milvus_unreachable_preserves_db_row(
    client: TestClient,
    db_session: Session,
    user_factory,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    embeddings = FakeEmbeddings(dim=4)
    store = FakeVectorStore()
    asset_dir = tmp_path / "assets"
    test_settings = make_test_settings(
        kb_asset_dir=asset_dir,
        docreader_engine="local",
        embedding_base_url="http://fake-embed.local/v1",
        embedding_api_key="fake-key",
        embedding_model="fake-embed-v1",
        embedding_dim=4,
        isolated_milvus_uri="http://fake-milvus:19530",
        isolated_milvus_collection="kb_del_col",
    )
    monkeypatch.setattr("backend.app.config.get_settings", lambda: test_settings)
    monkeypatch.setattr(kb_pipeline, "build_kb_embeddings", lambda _s: embeddings)
    monkeypatch.setattr(kb_pipeline, "build_kb_vector_backend", lambda _s: store)
    client.app.dependency_overrides[app_get_settings] = lambda: test_settings  # type: ignore[attr-defined]

    _, headers = user_factory("del_owner", role=Role.uploader)
    kb_id = client.post(
        "/api/knowledge-bases", json={"name": "删除一致性库"}, headers=headers
    ).json()["id"]

    up = client.post(
        f"/api/knowledge-bases/{kb_id}/sources/upload",
        files={"file": ("del.txt", "删除一致性验证文档内容。".encode(), "text/plain")},
        headers=headers,
    )
    assert up.status_code == 201
    src_id = up.json()["id"]
    assert len(store.records) >= 1
    assert (asset_dir / kb_id / src_id).is_dir()

    # Transient Milvus error during deletion -> 502 and DB source stays intact for retry
    store.fail_delete_with = IsolatedMilvusError("milvus rpc connection refused")
    fail_del = client.delete(f"/api/knowledge-bases/{kb_id}/sources/{src_id}", headers=headers)
    assert fail_del.status_code == 502
    assert db_session.get(KnowledgeSource, src_id) is not None

    # Recover Milvus -> deletion succeeds and cleans DB, chunks, disk dir, and vectors
    store.fail_delete_with = None
    ok_del = client.delete(f"/api/knowledge-bases/{kb_id}/sources/{src_id}", headers=headers)
    assert ok_del.status_code == 200
    assert db_session.get(KnowledgeSource, src_id) is None
    assert (
        db_session.scalar(
            select(KnowledgeChunk.id).where(KnowledgeChunk.source_id == src_id)
        )
        is None
    )
    assert not (asset_dir / kb_id / src_id).exists()
    assert store.records == {}


def test_reindex_promotes_generation_and_prunes_old_generation(
    client: TestClient,
    user_factory,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    embeddings = FakeEmbeddings(dim=4)
    store = FakeVectorStore()
    test_settings = make_test_settings(
        kb_asset_dir=tmp_path / "assets",
        docreader_engine="local",
        embedding_base_url="http://fake-embed.local/v1",
        embedding_api_key="fake-key",
        embedding_model="fake-embed-v1",
        embedding_dim=4,
        isolated_milvus_uri="http://fake-milvus:19530",
        isolated_milvus_collection="kb_reindex_col",
    )
    monkeypatch.setattr("backend.app.config.get_settings", lambda: test_settings)
    monkeypatch.setattr(kb_pipeline, "build_kb_embeddings", lambda _s: embeddings)
    monkeypatch.setattr(kb_pipeline, "build_kb_vector_backend", lambda _s: store)
    client.app.dependency_overrides[app_get_settings] = lambda: test_settings  # type: ignore[attr-defined]

    _, headers = user_factory("reindex_owner", role=Role.uploader)
    kb_id = client.post(
        "/api/knowledge-bases", json={"name": "双代重建库"}, headers=headers
    ).json()["id"]

    up = client.post(
        f"/api/knowledge-bases/{kb_id}/sources/upload",
        files={"file": ("gen.txt", "代际切换与旧代数清理测试文档。".encode(), "text/plain")},
        headers=headers,
    )
    assert up.status_code == 201
    assert all(rec["generation"] == 1 for rec in store.records.values())

    reindex = client.post(f"/api/knowledge-bases/{kb_id}/reindex", headers=headers)
    assert reindex.status_code == 200
    assert reindex.json()["generation"] == 2
    assert store.kept_generations[-1] == (kb_id, 2)
    assert all(rec["generation"] == 2 for rec in store.records.values())


def test_phase2_migration_upgrade_and_downgrade(tmp_path: Path) -> None:
    db_file = tmp_path / "phase2_mig.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    root = Path(__file__).resolve().parents[1]

    cfg = Config(str(root / "alembic.ini"))
    cfg.set_main_option("script_location", str(root / "migrations"))
    cfg.set_main_option("sqlalchemy.url", db_url)

    command.upgrade(cfg, "36ddcc21d0eb")
    engine = create_engine(db_url)
    try:
        cols_head = {c["name"] for c in inspect(engine).get_columns("knowledge_source")}
    finally:
        engine.dispose()

    expected_new = {
        "failed_stage",
        "parent_count",
        "child_count",
        "indexed_chunk_count",
        "parser_engine",
        "raw_asset_name",
    }
    assert expected_new.issubset(cols_head)

    command.downgrade(cfg, "c97f7ee38f68")
    engine = create_engine(db_url)
    try:
        cols_prev = {c["name"] for c in inspect(engine).get_columns("knowledge_source")}
    finally:
        engine.dispose()
    assert not expected_new.intersection(cols_prev)

    command.upgrade(cfg, "head")
