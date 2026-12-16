"""Tests for Phase 5 three-way consistency reconciliation (MySQL + Assets + Milvus)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from backend.app.services.isolated_milvus import IsolatedMilvusBackend
from backend.app.services.kb_pipeline import source_lock
from backend.app.services.reconcile import run_reconciliation
from backend.db.graph_models import (
    KgEntity,
    KgEntityEvidence,
    KgRelation,
    KgRelationEvidence,
)
from backend.db.knowledge_models import KnowledgeBase, KnowledgeChunk, KnowledgeSource
from backend.scripts import reconcile_kb
from tests.conftest import make_test_settings


class _FakeReconcileVectorStore:
    def __init__(self, records: list[dict]) -> None:
        self.records = {str(r["id"]): dict(r) for r in records}

    def iter_records(self, *, knowledge_base_id: str | None = None, batch_size: int = 200):
        for rec in list(self.records.values()):
            if knowledge_base_id and rec.get("knowledge_base_id") != knowledge_base_id:
                continue
            yield dict(rec)

    def delete_by_ids(self, *, ids, batch_size: int = 200) -> int:
        removed = 0
        for rid in ids:
            if self.records.pop(str(rid), None) is not None:
                removed += 1
        return removed


def test_reconcile_dry_run_and_repair_cleans_all_orphans_safely(
    db_session: Session,
    tmp_path: Path,
) -> None:
    asset_root = tmp_path / "kb_assets"
    now = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)

    kb = KnowledgeBase(name="对账库", created_by="u1", active_generation=2)
    db_session.add(kb)
    db_session.flush()

    ready_src = KnowledgeSource(
        knowledge_base_id=kb.id,
        filename="ready.txt",
        source_sha256="a" * 64,
        artifact_path="kb:1",
        status="ready",
        graph_status="ready",
        updated_at=now - timedelta(minutes=5),
    )
    inflight_src = KnowledgeSource(
        knowledge_base_id=kb.id,
        filename="inflight.txt",
        source_sha256="b" * 64,
        artifact_path="kb:2",
        status="indexing",
        updated_at=now - timedelta(minutes=2),
    )
    stuck_src = KnowledgeSource(
        knowledge_base_id=kb.id,
        filename="stuck.txt",
        source_sha256="c" * 64,
        artifact_path="kb:3",
        status="parsing",
        graph_status="building",
        updated_at=now - timedelta(minutes=120),
    )
    busy_stuck_src = KnowledgeSource(
        knowledge_base_id=kb.id,
        filename="busy.txt",
        source_sha256="d" * 64,
        artifact_path="kb:4",
        status="indexing",
        updated_at=now - timedelta(minutes=120),
    )
    deleted_src = KnowledgeSource(
        knowledge_base_id=kb.id,
        filename="deleted.txt",
        source_sha256="e" * 64,
        artifact_path="kb:5",
        status="deleted",
        updated_at=now - timedelta(minutes=10),
    )
    db_session.add_all([ready_src, inflight_src, stuck_src, busy_stuck_src, deleted_src])
    db_session.flush()

    ready_chunk = KnowledgeChunk(
        source_id=ready_src.id,
        sequence=0,
        start_offset=0,
        end_offset=10,
        content="有效分块",
        chunk_role="child",
    )
    deleted_chunk = KnowledgeChunk(
        source_id=deleted_src.id,
        sequence=0,
        start_offset=0,
        end_offset=10,
        content="已删来源分块",
        chunk_role="child",
    )
    db_session.add_all([ready_chunk, deleted_chunk])
    db_session.flush()

    # 图谱：保留的实体与关系 vs 孤立证据、孤立关系、孤立实体
    keep_e1 = KgEntity(knowledge_base_id=kb.id, name="FastAPI", entity_type="Product")
    keep_e2 = KgEntity(knowledge_base_id=kb.id, name="Milvus", entity_type="Product")
    orphan_ent = KgEntity(knowledge_base_id=kb.id, name="幽灵实体", entity_type="Concept")
    db_session.add_all([keep_e1, keep_e2, orphan_ent])
    db_session.flush()

    keep_rel = KgRelation(
        knowledge_base_id=kb.id,
        source_entity_id=keep_e1.id,
        target_entity_id=keep_e2.id,
        relation_type="检索",
        weight=8.0,
        source_chunk_id=ready_chunk.id,
    )
    orphan_rel = KgRelation(
        knowledge_base_id=kb.id,
        source_entity_id=keep_e1.id,
        target_entity_id=orphan_ent.id,
        relation_type="无效边",
        weight=1.0,
        source_chunk_id=None,
    )
    db_session.add_all([keep_rel, orphan_rel])
    db_session.flush()

    db_session.add_all(
        [
            KgEntityEvidence(
                knowledge_base_id=kb.id,
                entity_id=keep_e1.id,
                source_id=ready_src.id,
                chunk_id=ready_chunk.id,
            ),
            KgEntityEvidence(
                knowledge_base_id=kb.id,
                entity_id=keep_e2.id,
                source_id=ready_src.id,
                chunk_id=ready_chunk.id,
            ),
            KgEntityEvidence(
                knowledge_base_id=kb.id,
                entity_id=orphan_ent.id,
                source_id=deleted_src.id,
                chunk_id=deleted_chunk.id,
            ),
            KgRelationEvidence(
                knowledge_base_id=kb.id,
                relation_id=keep_rel.id,
                source_id=ready_src.id,
                chunk_id=ready_chunk.id,
            ),
            KgRelationEvidence(
                knowledge_base_id=kb.id,
                relation_id=orphan_rel.id,
                source_id=deleted_src.id,
                chunk_id=deleted_chunk.id,
            ),
        ]
    )
    db_session.commit()

    # 磁盘目录：正常来源目录 + 孤立来源目录 + 孤立 KB 目录
    (asset_root / kb.id / ready_src.id).mkdir(parents=True)
    (asset_root / kb.id / "ghost-src").mkdir(parents=True)
    (asset_root / "ghost-kb" / "any-src").mkdir(parents=True)

    # 向量：正常向量 + 在途向量（保护）+ 孤立来源向量 + 过期代数向量
    vector_store = _FakeReconcileVectorStore(
        [
            {
                "id": "vec-valid",
                "knowledge_base_id": kb.id,
                "generation": 2,
                "source_id": ready_src.id,
                "chunk_id": ready_chunk.id,
            },
            {
                "id": "vec-inflight",
                "knowledge_base_id": kb.id,
                "generation": 2,
                "source_id": inflight_src.id,
                "chunk_id": "pending-chunk",
            },
            {
                "id": "vec-orphan-src",
                "knowledge_base_id": kb.id,
                "generation": 2,
                "source_id": "deleted-src",
                "chunk_id": "deleted-chunk",
            },
            {
                "id": "vec-stale-gen",
                "knowledge_base_id": kb.id,
                "generation": 1,
                "source_id": ready_src.id,
                "chunk_id": ready_chunk.id,
            },
        ]
    )

    settings = make_test_settings(kb_asset_dir=asset_root)

    # 1) dry-run：准确报告全部异常且零副作用
    dry = run_reconciliation(
        db_session,
        settings=settings,
        vector_store=vector_store,
        stale_minutes=60,
        repair=False,
        now=now,
    )
    assert dry.mode == "dry_run"
    assert dry.vectors["orphan_ids"] == ["vec-orphan-src"]
    assert dry.vectors["stale_generation_ids"] == ["vec-stale-gen"]
    assert len(dry.graph["orphan_entity_evidences"]) == 1
    assert len(dry.graph["orphan_relation_evidences"]) == 1
    assert dry.graph["orphan_relations"] == [orphan_rel.id]
    assert dry.graph["orphan_entities"] == [orphan_ent.id]
    assert dry.assets["orphan_kb_dirs"] == ["ghost-kb"]
    assert dry.assets["orphan_source_dirs"] == [f"{kb.id}/ghost-src"]
    assert set(dry.stale_sources["stuck_source_ids"]) == {stuck_src.id, busy_stuck_src.id}
    assert dry.stale_sources["stuck_graph_source_ids"] == [stuck_src.id]
    assert dry.total_issues >= 10
    assert len(vector_store.records) == 4
    assert (asset_root / "ghost-kb").is_dir()

    # 2) repair：持有 busy_stuck_src 的锁时，跳过 busy_stuck_src，其余全部修复
    with source_lock(db_session, busy_stuck_src.id):
        repaired = run_reconciliation(
            db_session,
            settings=settings,
            vector_store=vector_store,
            stale_minutes=60,
            repair=True,
            now=now,
        )

    assert repaired.mode == "repair"
    assert repaired.vectors["deleted_count"] == 2
    assert set(vector_store.records) == {"vec-valid", "vec-inflight"}
    assert not (asset_root / "ghost-kb").exists()
    assert not (asset_root / kb.id / "ghost-src").exists()
    assert (asset_root / kb.id / ready_src.id).is_dir()

    assert db_session.get(KgEntity, orphan_ent.id) is None
    assert db_session.get(KgRelation, orphan_rel.id) is None
    assert db_session.get(KgEntity, keep_e1.id) is not None
    assert db_session.get(KgRelation, keep_rel.id) is not None

    db_session.refresh(stuck_src)
    db_session.refresh(busy_stuck_src)
    assert stuck_src.status == "failed"
    assert stuck_src.failed_stage == "reconcile"
    assert stuck_src.graph_status == "failed"
    assert busy_stuck_src.status == "indexing"
    assert repaired.stale_sources["skipped_busy_ids"] == [busy_stuck_src.id]

    # 3) 释放锁并收敛 busy_stuck_src 后，再次 dry-run 异常清零
    run_reconciliation(
        db_session,
        settings=settings,
        vector_store=vector_store,
        stale_minutes=60,
        repair=True,
        now=now,
    )
    clean_check = run_reconciliation(
        db_session,
        settings=settings,
        vector_store=vector_store,
        stale_minutes=60,
        repair=False,
        now=now,
    )
    assert clean_check.total_issues == 0
    assert (
        db_session.scalar(
            select(KnowledgeSource.status).where(KnowledgeSource.id == busy_stuck_src.id)
        )
        == "failed"
    )
    assert db_session.execute(text("SELECT 1")).scalar_one() == 1


def test_isolated_milvus_iter_records_and_delete_by_ids(monkeypatch) -> None:
    class _FakeIterator:
        def __init__(self, batches: list[list[dict]]) -> None:
            self._batches = list(batches)
            self.closed = False

        def next(self) -> list[dict]:
            return self._batches.pop(0) if self._batches else []

        def close(self) -> None:
            self.closed = True

    class _FakeMilvusClient:
        def __init__(self, **_kwargs) -> None:
            self.deleted_batches: list[list[str]] = []
            self.use_iterator = True

        def has_collection(self, _name: str) -> bool:
            return True

        def query_iterator(self, **_kwargs):
            return _FakeIterator(
                [
                    [{"id": "id1", "knowledge_base_id": "kb1"}],
                    [{"id": "id2", "knowledge_base_id": "kb1"}],
                ]
            )

        def query(self, **_kwargs):
            return [{"id": "id3", "knowledge_base_id": "kb1"}]

        def delete(self, *, collection_name: str, ids: list[str]) -> None:
            self.deleted_batches.append(list(ids))

    fake_client = _FakeMilvusClient()
    monkeypatch.setattr(
        "backend.app.services.isolated_milvus.MilvusClient", lambda **_kw: fake_client
    )
    backend = IsolatedMilvusBackend(
        uri="http://mock:19530", collection_name="test_col", dimension=4
    )

    rows = list(backend.iter_records(knowledge_base_id="kb1", batch_size=1))
    assert [r["id"] for r in rows] == ["id1", "id2"]

    # 回退到 query() 分页路径
    delattr(_FakeMilvusClient, "query_iterator")
    fallback_rows = list(backend.iter_records(batch_size=10))
    assert [r["id"] for r in fallback_rows] == ["id3"]

    deleted = backend.delete_by_ids(ids=["id1", "id1", "id2", "id3"], batch_size=2)
    assert deleted == 3
    assert fake_client.deleted_batches == [["id1", "id2"], ["id3"]]


def test_reconcile_cli_dry_run_json_and_strict_exit_code(
    db_session: Session,
    monkeypatch,
    capsys,
    tmp_path: Path,
) -> None:
    asset_root = tmp_path / "cli_assets"
    (asset_root / "orphan-kb").mkdir(parents=True)
    settings = make_test_settings(kb_asset_dir=asset_root)

    class _SessionCtx:
        def __enter__(self) -> Session:
            return db_session

        def __exit__(self, *_args) -> None:
            return None

    monkeypatch.setattr(reconcile_kb, "get_settings", lambda: settings)
    monkeypatch.setattr(reconcile_kb, "get_session_factory", lambda: (lambda: _SessionCtx()))

    code = reconcile_kb.main(["--dry-run", "--json", "--strict"])
    assert code == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "dry_run"
    assert payload["assets"]["orphan_kb_dirs"] == ["orphan-kb"]

    # 文本输出修复模式
    code_repair = reconcile_kb.main(["--repair"])
    assert code_repair == 0
    out_text = capsys.readouterr().out
    assert "知识库三方一致性对账报告 (repair)" in out_text
    assert not (asset_root / "orphan-kb").exists()


def test_reconcile_stale_connector_sync_job(db_session: Session, tmp_path: Path) -> None:
    from datetime import UTC, datetime, timedelta

    from backend.app.services.reconcile import reconcile_stale_sources
    from backend.db.connector_models import ConnectorSyncJob, DataSourceConnector
    from backend.db.knowledge_models import KnowledgeBase

    kb = KnowledgeBase(name="Reconcile Sync KB", created_by="u1")
    db_session.add(kb)
    db_session.flush()
    conn = DataSourceConnector(
        knowledge_base_id=kb.id,
        connector_type="local_dir",
        name="Local",
        config_json={"path": str(tmp_path)},
        last_sync_status="running",
    )
    db_session.add(conn)
    db_session.flush()
    old_time = datetime.now(UTC) - timedelta(hours=3)
    stuck_job = ConnectorSyncJob(
        knowledge_base_id=kb.id,
        connector_id=conn.id,
        status="running",
        created_at=old_time,
        updated_at=old_time,
    )
    db_session.add(stuck_job)
    db_session.commit()

    dry = reconcile_stale_sources(db_session, kb_id=kb.id, stale_minutes=60, repair=False)
    assert stuck_job.id in dry["stuck_sync_job_ids"]

    repaired = reconcile_stale_sources(db_session, kb_id=kb.id, stale_minutes=60, repair=True)
    assert repaired["marked_sync_jobs_count"] == 1
    db_session.refresh(stuck_job)
    db_session.refresh(conn)
    assert stuck_job.status == "failed"
    assert conn.last_sync_status == "failed"
