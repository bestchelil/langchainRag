"""三方数据一致性对账与安全清理服务（MySQL + 本地资产目录 + 隔离 Milvus 向量库）。"""

from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import delete, inspect, select
from sqlalchemy.orm import Session

from backend.app.services.kb_pipeline import (
    SourceBusyError,
    build_kb_vector_backend,
    source_lock,
)
from backend.db.graph_models import (
    KgEntity,
    KgEntityEvidence,
    KgRelation,
    KgRelationEvidence,
)
from backend.db.knowledge_models import KnowledgeBase, KnowledgeChunk, KnowledgeSource

IN_FLIGHT_STATUSES = frozenset({"pending", "parsing", "chunked", "indexing"})
STUCK_STATUSES = frozenset({"pending", "parsing", "chunked", "indexing", "deleting"})


@dataclass
class ReconcileReport:
    """三方一致性巡检与修复报告。"""

    checked_at: str
    mode: Literal["dry_run", "repair"]
    scope_kb_id: str | None
    vectors: dict[str, Any] = field(default_factory=dict)
    graph: dict[str, Any] = field(default_factory=dict)
    assets: dict[str, Any] = field(default_factory=dict)
    stale_sources: dict[str, Any] = field(default_factory=dict)

    @property
    def total_issues(self) -> int:
        v_issues = len(self.vectors.get("orphan_ids", [])) + len(
            self.vectors.get("stale_generation_ids", [])
        )
        g_issues = (
            len(self.graph.get("orphan_entity_evidences", []))
            + len(self.graph.get("orphan_relation_evidences", []))
            + len(self.graph.get("orphan_relations", []))
            + len(self.graph.get("orphan_entities", []))
        )
        a_issues = len(self.assets.get("orphan_kb_dirs", [])) + len(
            self.assets.get("orphan_source_dirs", [])
        )
        s_issues = (
            len(self.stale_sources.get("stuck_source_ids", []))
            + len(self.stale_sources.get("stuck_graph_source_ids", []))
            + len(self.stale_sources.get("stuck_sync_job_ids", []))
            + len(self.stale_sources.get("stuck_kb_job_ids", []))
        )
        return v_issues + g_issues + a_issues + s_issues

    def to_dict(self) -> dict[str, Any]:
        return {
            "checked_at": self.checked_at,
            "mode": self.mode,
            "scope_kb_id": self.scope_kb_id,
            "total_issues": self.total_issues,
            "vectors": self.vectors,
            "graph": self.graph,
            "assets": self.assets,
            "stale_sources": self.stale_sources,
        }


def reconcile_vectors(
    session: Session,
    vector_store: Any,
    *,
    kb_id: str | None = None,
    repair: bool = False,
) -> dict[str, Any]:
    """核对隔离 Milvus 与 MySQL 的向量一致性；保护在途活跃文档不被误删。"""
    iter_fn = getattr(vector_store, "iter_records", None) if vector_store is not None else None
    delete_fn = getattr(vector_store, "delete_by_ids", None) if vector_store is not None else None
    if not callable(iter_fn):
        return {
            "status": "skipped",
            "reason": "vector_store_unconfigured",
            "scanned": 0,
            "orphan_ids": [],
            "stale_generation_ids": [],
            "deleted_count": 0,
        }

    kb_stmt = select(KnowledgeBase)
    if kb_id:
        kb_stmt = kb_stmt.where(KnowledgeBase.id == kb_id)
    kb_map = {
        kb.id: (int(kb.active_generation or 1), kb.embedding_model_id)
        for kb in session.scalars(kb_stmt).all()
    }

    src_stmt = select(KnowledgeSource.id, KnowledgeSource.knowledge_base_id, KnowledgeSource.status)
    if kb_id:
        src_stmt = src_stmt.where(KnowledgeSource.knowledge_base_id == kb_id)
    source_map = {sid: (skb, status) for sid, skb, status in session.execute(src_stmt).all()}

    chunk_stmt = select(KnowledgeChunk.id).join(
        KnowledgeSource, KnowledgeChunk.source_id == KnowledgeSource.id
    )
    if kb_id:
        chunk_stmt = chunk_stmt.where(KnowledgeSource.knowledge_base_id == kb_id)
    valid_chunk_ids = set(session.scalars(chunk_stmt).all())

    scanned = 0
    orphan_ids: list[str] = []
    stale_generation_ids: list[str] = []

    for rec in iter_fn(knowledge_base_id=kb_id):
        scanned += 1
        rid = str(rec.get("id") or "").strip()
        r_kb = str(rec.get("knowledge_base_id") or "").strip()
        r_src = str(rec.get("source_id") or "").strip()
        r_cid = str(rec.get("chunk_id") or "").strip()
        r_gen = rec.get("generation")
        if not rid:
            continue
        if kb_id and r_kb != kb_id:
            continue

        kb_info = kb_map.get(r_kb)
        if kb_info is None:
            orphan_ids.append(rid)
            continue

        src_info = source_map.get(r_src)
        if src_info is None or src_info[0] != r_kb or src_info[1] == "deleted":
            orphan_ids.append(rid)
            continue

        src_status = src_info[1]
        if src_status in IN_FLIGHT_STATUSES:
            # 正在入库的文档可能尚未切完所有分块，避免在途竞态误删
            continue

        if src_status in {"ready", "failed"} and r_cid not in valid_chunk_ids:
            orphan_ids.append(rid)
            continue

        active_gen, _ = kb_info
        if isinstance(r_gen, int) and not isinstance(r_gen, bool) and r_gen != active_gen:
            stale_generation_ids.append(rid)

    deleted_count = 0
    to_delete = [*orphan_ids, *stale_generation_ids]
    if repair and to_delete and callable(delete_fn):
        deleted_count = int(delete_fn(ids=to_delete) or 0)

    return {
        "status": "ok",
        "scanned": scanned,
        "orphan_ids": orphan_ids,
        "stale_generation_ids": stale_generation_ids,
        "deleted_count": deleted_count,
    }


def reconcile_graph(
    session: Session,
    *,
    kb_id: str | None = None,
    repair: bool = False,
) -> dict[str, Any]:
    """核对知识图谱证据关联表、孤立关系边与孤立实体节点。"""
    bind = session.get_bind()
    existing_tables = set(inspect(bind).get_table_names()) if bind is not None else set()
    required = {
        "kg_entity",
        "kg_relation",
        "kg_entity_evidence",
        "kg_relation_evidence",
        "knowledge_source",
        "knowledge_chunk",
    }
    if not required.issubset(existing_tables):
        return {
            "status": "skipped",
            "orphan_entity_evidences": [],
            "orphan_relation_evidences": [],
            "orphan_relations": [],
            "orphan_entities": [],
            "deleted_entity_evidences": 0,
            "deleted_relation_evidences": 0,
            "deleted_relations": 0,
            "deleted_entities": 0,
        }

    valid_sources = set(
        session.scalars(
            select(KnowledgeSource.id).where(KnowledgeSource.status != "deleted")
        ).all()
    )
    valid_chunks = set(session.scalars(select(KnowledgeChunk.id)).all())

    ent_stmt = select(KgEntity)
    rel_stmt = select(KgRelation)
    ent_ev_stmt = select(KgEntityEvidence)
    rel_ev_stmt = select(KgRelationEvidence)
    if kb_id:
        ent_stmt = ent_stmt.where(KgEntity.knowledge_base_id == kb_id)
        rel_stmt = rel_stmt.where(KgRelation.knowledge_base_id == kb_id)
        ent_ev_stmt = ent_ev_stmt.where(KgEntityEvidence.knowledge_base_id == kb_id)
        rel_ev_stmt = rel_ev_stmt.where(KgRelationEvidence.knowledge_base_id == kb_id)

    entities = list(session.scalars(ent_stmt).all())
    relations = list(session.scalars(rel_stmt).all())
    entity_ids = {e.id for e in entities}
    relation_ids = {r.id for r in relations}

    ent_evidences = list(session.scalars(ent_ev_stmt).all())
    rel_evidences = list(session.scalars(rel_ev_stmt).all())

    orphan_ent_ev_ids = [
        ev.id
        for ev in ent_evidences
        if ev.entity_id not in entity_ids
        or ev.source_id not in valid_sources
        or ev.chunk_id not in valid_chunks
    ]
    orphan_rel_ev_ids = [
        ev.id
        for ev in rel_evidences
        if ev.relation_id not in relation_ids
        or ev.source_id not in valid_sources
        or ev.chunk_id not in valid_chunks
    ]

    orphan_ent_ev_set = set(orphan_ent_ev_ids)
    orphan_rel_ev_set = set(orphan_rel_ev_ids)

    surviving_rel_ids = {
        ev.relation_id for ev in rel_evidences if ev.id not in orphan_rel_ev_set
    }
    orphan_rel_ids = [
        r.id
        for r in relations
        if r.id not in surviving_rel_ids
        and (not r.source_chunk_id or r.source_chunk_id not in valid_chunks)
    ]
    orphan_rel_set = set(orphan_rel_ids)

    surviving_ent_ids = {
        ev.entity_id for ev in ent_evidences if ev.id not in orphan_ent_ev_set
    }
    referenced_by_surviving_rel: set[str] = set()
    for r in relations:
        if r.id not in orphan_rel_set:
            referenced_by_surviving_rel.add(r.source_entity_id)
            referenced_by_surviving_rel.add(r.target_entity_id)

    orphan_ent_ids = [
        e.id
        for e in entities
        if e.id not in surviving_ent_ids and e.id not in referenced_by_surviving_rel
    ]

    deleted_rel_ev = 0
    deleted_ent_ev = 0
    deleted_rels = 0
    deleted_ents = 0

    if repair:
        if orphan_rel_ev_ids:
            session.execute(
                delete(KgRelationEvidence).where(KgRelationEvidence.id.in_(orphan_rel_ev_ids))
            )
            deleted_rel_ev = len(orphan_rel_ev_ids)
        if orphan_ent_ev_ids:
            session.execute(
                delete(KgEntityEvidence).where(KgEntityEvidence.id.in_(orphan_ent_ev_ids))
            )
            deleted_ent_ev = len(orphan_ent_ev_ids)
        session.flush()

        if orphan_rel_ids:
            session.execute(delete(KgRelation).where(KgRelation.id.in_(orphan_rel_ids)))
            deleted_rels = len(orphan_rel_ids)
            session.flush()

        if orphan_ent_ids:
            session.execute(delete(KgEntity).where(KgEntity.id.in_(orphan_ent_ids)))
            deleted_ents = len(orphan_ent_ids)
            session.flush()

    return {
        "status": "ok",
        "orphan_entity_evidences": orphan_ent_ev_ids,
        "orphan_relation_evidences": orphan_rel_ev_ids,
        "orphan_relations": orphan_rel_ids,
        "orphan_entities": orphan_ent_ids,
        "deleted_entity_evidences": deleted_ent_ev,
        "deleted_relation_evidences": deleted_rel_ev,
        "deleted_relations": deleted_rels,
        "deleted_entities": deleted_ents,
    }


def reconcile_assets(
    session: Session,
    *,
    asset_root: Path,
    kb_id: str | None = None,
    repair: bool = False,
) -> dict[str, Any]:
    """核对本地磁盘资产目录（kb_asset_dir/{kb_id}/{source_id}）与 MySQL 记录一致性。"""
    if not asset_root.is_dir():
        return {
            "status": "skipped",
            "scanned_dirs": 0,
            "orphan_kb_dirs": [],
            "orphan_source_dirs": [],
            "deleted_dirs": 0,
        }

    resolved_root = asset_root.resolve()
    valid_kb_ids = set(session.scalars(select(KnowledgeBase.id)).all())
    valid_source_pairs = set(
        session.execute(
            select(KnowledgeSource.knowledge_base_id, KnowledgeSource.id).where(
                KnowledgeSource.status != "deleted"
            )
        ).all()
    )

    scanned_dirs = 0
    orphan_kb_dirs: list[str] = []
    orphan_source_dirs: list[str] = []
    deleted_dirs = 0

    for kb_entry in sorted(resolved_root.iterdir()):
        if kb_entry.is_symlink() or not kb_entry.is_dir():
            continue
        if kb_id and kb_entry.name != kb_id:
            continue
        resolved_kb_dir = kb_entry.resolve()
        if resolved_root not in resolved_kb_dir.parents:
            continue
        scanned_dirs += 1

        if kb_entry.name not in valid_kb_ids:
            orphan_kb_dirs.append(kb_entry.name)
            if repair:
                shutil.rmtree(resolved_kb_dir, ignore_errors=True)
                deleted_dirs += 1
            continue

        for src_entry in sorted(resolved_kb_dir.iterdir()):
            if src_entry.is_symlink() or not src_entry.is_dir():
                continue
            resolved_src_dir = src_entry.resolve()
            if resolved_kb_dir not in resolved_src_dir.parents:
                continue
            scanned_dirs += 1
            if (kb_entry.name, src_entry.name) not in valid_source_pairs:
                orphan_source_dirs.append(f"{kb_entry.name}/{src_entry.name}")
                if repair:
                    shutil.rmtree(resolved_src_dir, ignore_errors=True)
                    deleted_dirs += 1

    return {
        "status": "ok",
        "scanned_dirs": scanned_dirs,
        "orphan_kb_dirs": orphan_kb_dirs,
        "orphan_source_dirs": orphan_source_dirs,
        "deleted_dirs": deleted_dirs,
    }


def _normalize_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def reconcile_stale_sources(
    session: Session,
    *,
    kb_id: str | None = None,
    stale_minutes: int = 60,
    repair: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """检测并安全收敛长期卡死在中间状态的来源文档（跳过仍持有 source_lock 的活跃任务）。"""
    current_time = now or datetime.now(UTC)
    cutoff = current_time - timedelta(minutes=max(1, int(stale_minutes)))

    stmt = select(KnowledgeSource).where(KnowledgeSource.status != "deleted")
    if kb_id:
        stmt = stmt.where(KnowledgeSource.knowledge_base_id == kb_id)

    stuck_sources: list[KnowledgeSource] = []
    stuck_graph_sources: list[KnowledgeSource] = []
    for src in session.scalars(stmt).all():
        updated = _normalize_utc(src.updated_at or src.created_at)
        if updated is None or updated >= cutoff:
            continue
        if src.status in STUCK_STATUSES:
            stuck_sources.append(src)
        if src.graph_status == "building":
            stuck_graph_sources.append(src)

    stuck_source_ids = [s.id for s in stuck_sources]
    stuck_graph_source_ids = [s.id for s in stuck_graph_sources]
    stuck_set = set(stuck_source_ids)
    stuck_graph_set = set(stuck_graph_source_ids)

    marked_failed_count = 0
    skipped_busy_ids: list[str] = []

    if repair:
        by_id = {s.id: s for s in [*stuck_sources, *stuck_graph_sources]}
        for sid, src in by_id.items():
            try:
                with source_lock(session, sid):
                    if sid in stuck_set:
                        src.status = "failed"
                        src.failed_stage = "reconcile"
                        src.error_message = (
                            f"任务卡死超过 {stale_minutes} 分钟，已由对账脚本收敛标记为失败"
                        )
                    if sid in stuck_graph_set:
                        src.graph_status = "failed"
                        src.graph_error = (
                            f"图谱构建卡死超过 {stale_minutes} 分钟，已由对账脚本收敛标记为失败"
                        )
                    marked_failed_count += 1
            except SourceBusyError:
                skipped_busy_ids.append(sid)
        session.flush()

    stuck_sync_job_ids: list[str] = []
    marked_sync_jobs_count = 0
    existing_tables = set(inspect(session.connection()).get_table_names())
    if "connector_sync_job" in existing_tables:
        from backend.db.connector_models import ConnectorSyncJob, DataSourceConnector

        job_stmt = select(ConnectorSyncJob).where(
            ConnectorSyncJob.status.in_(["pending", "running"])
        )
        if kb_id:
            job_stmt = job_stmt.where(ConnectorSyncJob.knowledge_base_id == kb_id)
        for job in session.scalars(job_stmt).all():
            updated_job = _normalize_utc(job.updated_at or job.created_at)
            if updated_job is None or updated_job >= cutoff:
                continue
            stuck_sync_job_ids.append(job.id)
            if repair:
                job.status = "failed"
                job.finished_at = current_time
                job.error_message = (
                    f"同步任务卡死超过 {stale_minutes} 分钟，已由对账脚本收敛标记为失败"
                )
                conn = session.get(DataSourceConnector, job.connector_id)
                if conn is not None and conn.last_sync_status == "running":
                    conn.last_sync_status = "failed"
                    conn.last_error = job.error_message
                marked_sync_jobs_count += 1
        if repair and marked_sync_jobs_count:
            session.flush()

    stuck_kb_job_ids: list[str] = []
    marked_kb_jobs_count = 0
    if "kb_job" in existing_tables:
        from backend.db.job_models import ACTIVE_JOB_STATUSES, KbJob

        kb_job_stmt = select(KbJob).where(KbJob.status.in_(tuple(ACTIVE_JOB_STATUSES)))
        if kb_id:
            kb_job_stmt = kb_job_stmt.where(KbJob.knowledge_base_id == kb_id)
        for job in session.scalars(kb_job_stmt).all():
            updated_kb_job = _normalize_utc(job.updated_at or job.created_at)
            if updated_kb_job is None or updated_kb_job >= cutoff:
                continue
            stuck_kb_job_ids.append(job.id)
            if repair:
                job.status = "failed"
                job.stage = "failed"
                job.finished_at = current_time
                job.error_message = (
                    f"异步任务卡死超过 {stale_minutes} 分钟，已由对账脚本收敛标记为失败"
                )
                job.message = job.error_message
                marked_kb_jobs_count += 1
        if repair and marked_kb_jobs_count:
            session.flush()

    return {
        "status": "ok",
        "stale_minutes": int(stale_minutes),
        "stuck_source_ids": stuck_source_ids,
        "stuck_graph_source_ids": stuck_graph_source_ids,
        "stuck_sync_job_ids": stuck_sync_job_ids,
        "stuck_kb_job_ids": stuck_kb_job_ids,
        "marked_failed_count": marked_failed_count,
        "marked_sync_jobs_count": marked_sync_jobs_count,
        "marked_kb_jobs_count": marked_kb_jobs_count,
        "skipped_busy_ids": skipped_busy_ids,
    }


def run_reconciliation(
    session: Session,
    *,
    settings: Any,
    vector_store: Any = None,
    kb_id: str | None = None,
    stale_minutes: int = 60,
    repair: bool = False,
    now: datetime | None = None,
) -> ReconcileReport:
    """执行完整三方（MySQL / 本地资产 / 隔离 Milvus）一致性巡检或安全修复。"""
    active_store = vector_store
    if active_store is None and settings is not None:
        uri = str(getattr(settings, "isolated_milvus_uri", "") or "").strip()
        col = str(getattr(settings, "isolated_milvus_collection", "") or "").strip()
        if uri and col:
            active_store = build_kb_vector_backend(settings)

    asset_root = Path(getattr(settings, "kb_asset_dir", Path("data/kb_assets")))

    vectors_res = reconcile_vectors(session, active_store, kb_id=kb_id, repair=repair)
    graph_res = reconcile_graph(session, kb_id=kb_id, repair=repair)
    assets_res = reconcile_assets(session, asset_root=asset_root, kb_id=kb_id, repair=repair)
    stale_res = reconcile_stale_sources(
        session,
        kb_id=kb_id,
        stale_minutes=stale_minutes,
        repair=repair,
        now=now,
    )

    if repair:
        session.commit()

    return ReconcileReport(
        checked_at=(now or datetime.now(UTC)).isoformat(),
        mode="repair" if repair else "dry_run",
        scope_kb_id=kb_id,
        vectors=vectors_res,
        graph=graph_res,
        assets=assets_res,
        stale_sources=stale_res,
    )
