"""Tests for KB chunk_config validation/overrides, port contracts, and docparser wiring."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.core.ports import EmbeddingProvider, VectorStore
from backend.app.services.ingestion.pipeline import ingest_kb_document
from backend.db.knowledge_models import KnowledgeBase, KnowledgeChunk
from backend.db.models import Role
from tests.conftest import make_test_settings


def test_patch_kb_chunk_config_validation_and_persistence(
    client: TestClient,
    user_factory,
) -> None:
    _, headers = user_factory("kb_cfg_owner", role=Role.uploader)
    create_resp = client.post(
        "/api/knowledge-bases",
        json={"name": "切分配置测试库"},
        headers=headers,
    )
    assert create_resp.status_code == 201
    kb_id = create_resp.json()["id"]

    # Out-of-range parent_chunk_size (< 200) -> 422
    bad_range = client.patch(
        f"/api/knowledge-bases/{kb_id}",
        json={"chunk_config": {"parent_chunk_size": 100}},
        headers=headers,
    )
    assert bad_range.status_code == 422

    # child_chunk_size > parent_chunk_size -> 422
    bad_relation = client.patch(
        f"/api/knowledge-bases/{kb_id}",
        json={"chunk_config": {"parent_chunk_size": 300, "child_chunk_size": 400}},
        headers=headers,
    )
    assert bad_relation.status_code == 422

    # overlap >= size -> 422
    bad_overlap = client.patch(
        f"/api/knowledge-bases/{kb_id}",
        json={"chunk_config": {"child_chunk_size": 100, "child_chunk_overlap": 100}},
        headers=headers,
    )
    assert bad_overlap.status_code == 422

    # Valid config persists cleanly
    ok = client.patch(
        f"/api/knowledge-bases/{kb_id}",
        json={
            "chunk_config": {
                "parent_chunk_size": 400,
                "parent_chunk_overlap": 40,
                "child_chunk_size": 80,
                "child_chunk_overlap": 10,
            }
        },
        headers=headers,
    )
    assert ok.status_code == 200
    assert ok.json()["chunk_config"] == {
        "parent_chunk_size": 400,
        "parent_chunk_overlap": 40,
        "child_chunk_size": 80,
        "child_chunk_overlap": 10,
    }


def test_kb_chunk_config_overrides_global_settings(
    db_session: Session,
    tmp_path: Path,
) -> None:
    kb_small = KnowledgeBase(
        name="小块知识库",
        created_by="u1",
        chunk_config={
            "parent_chunk_size": 250,
            "parent_chunk_overlap": 0,
            "child_chunk_size": 60,
            "child_chunk_overlap": 0,
        },
    )
    kb_large = KnowledgeBase(
        name="大块知识库",
        created_by="u1",
        chunk_config={
            "parent_chunk_size": 2000,
            "parent_chunk_overlap": 0,
            "child_chunk_size": 800,
            "child_chunk_overlap": 0,
        },
    )
    db_session.add_all([kb_small, kb_large])
    db_session.commit()

    # Global settings intentionally keep large defaults while kb_small uses tiny sizes.
    settings = make_test_settings(
        kb_asset_dir=tmp_path / "assets",
        docreader_engine="local",
        parent_chunk_size=1800,
        child_chunk_size=600,
    )
    sample_text = "\n\n".join(
        f"第{i}段内容用于验证不同知识库采用不同的父子切分粒度配置是否生效，包含足够多的中文句子。"
        for i in range(1, 18)
    ).encode("utf-8")

    res_small = ingest_kb_document(
        db_session,
        knowledge_base_id=kb_small.id,
        filename="sample.txt",
        content=sample_text,
        settings=settings,
        asset_root=tmp_path / "assets",
        kb=kb_small,
    )
    res_large = ingest_kb_document(
        db_session,
        knowledge_base_id=kb_large.id,
        filename="sample.txt",
        content=sample_text,
        settings=settings,
        asset_root=tmp_path / "assets",
        kb=kb_large,
    )

    assert res_small.status == "chunked"
    assert res_large.status == "chunked"
    assert res_small.child_count > res_large.child_count

    small_children = list(
        db_session.scalars(
            select(KnowledgeChunk).where(
                KnowledgeChunk.source_id == res_small.source_id,
                KnowledgeChunk.chunk_role == "child",
            )
        ).all()
    )
    assert small_children
    assert max(len(c.content) for c in small_children) <= 120


def test_legacy_parser_transition_files_removed_and_ports_exist() -> None:
    root = Path(__file__).resolve().parents[1]
    legacy_paths = [
        root / "backend/app/services/extractor.py",
        root / "backend/app/services/layout_grouping.py",
        root / "backend/app/services/weknora_reader.py",
        root / "backend/app/services/weknora_grpc.py",
        root / "backend/app/services/ingestion/unified_parser.py",
    ]
    for path in legacy_paths:
        assert not path.exists(), f"旧解析过渡文件未清理: {path}"

    assert hasattr(EmbeddingProvider, "embed_documents")
    assert hasattr(EmbeddingProvider, "embed_query")
    assert hasattr(VectorStore, "ensure_collection")
    assert hasattr(VectorStore, "upsert")
    assert hasattr(VectorStore, "search")
    assert hasattr(VectorStore, "delete_source_vectors")
    assert hasattr(VectorStore, "delete_stale_generations")
