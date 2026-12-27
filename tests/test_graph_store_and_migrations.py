"""Phase 4 测试：GraphStore 索引证据表、多文档共现与单文档零残留撤回。"""

from __future__ import annotations

import json
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import Session

from backend.app.core.ports import GraphStore
from backend.app.services.graph_rag import (
    MySQLGraphStore,
    delete_source_graph,
    extract_graph_two_stage,
    extract_source_graph,
    get_kb_graph_overview,
    graph_search,
)
from backend.db.graph_models import (
    KgEntity,
    KgEntityEvidence,
    KgRelation,
    KgRelationEvidence,
)
from backend.db.knowledge_models import KnowledgeBase, KnowledgeChunk, KnowledgeSource


def _seed_source_with_chunks(
    session: Session,
    *,
    kb_id: str,
    filename: str,
    contents: list[str],
    status: str = "ready",
) -> tuple[KnowledgeSource, list[KnowledgeChunk]]:
    src = KnowledgeSource(
        knowledge_base_id=kb_id,
        filename=filename,
        source_sha256=f"{kb_id}-{filename}".ljust(64, "0")[:64],
        artifact_path=f"kb:{kb_id}/{filename}",
        status=status,
    )
    session.add(src)
    session.flush()

    chunks: list[KnowledgeChunk] = []
    for seq, text in enumerate(contents):
        c = KnowledgeChunk(
            source_id=src.id,
            sequence=seq,
            start_offset=0,
            end_offset=len(text),
            content=text,
            chunk_role="child",
            page=seq + 1,
        )
        session.add(c)
        chunks.append(c)
    session.flush()
    return src, chunks


def test_mysql_graph_store_satisfies_protocol_and_retract_zero_residue(
    db_session: Session,
) -> None:
    kb = KnowledgeBase(name="图谱证据测试库", created_by="u1")
    db_session.add(kb)
    db_session.flush()

    store: GraphStore = MySQLGraphStore(db_session)

    src_a, chunks_a = _seed_source_with_chunks(
        db_session,
        kb_id=kb.id,
        filename="doc_a.md",
        contents=["FastAPI 依赖 Pydantic，并使用 Uvicorn"],
    )
    src_b, chunks_b = _seed_source_with_chunks(
        db_session,
        kb_id=kb.id,
        filename="doc_b.md",
        contents=["FastAPI 依赖 Pydantic，并与 SQLAlchemy 配合"],
    )

    def _invoke_a(prompt: str) -> str:
        if "Extract all entities" in prompt:
            return json.dumps([
                {"title": "FastAPI", "type": "Product", "description": "Web 框架"},
                {"title": "Pydantic", "type": "Product", "description": "数据校验库"},
                {"title": "Uvicorn", "type": "Product", "description": "ASGI 服务器"},
            ])
        return json.dumps([
            {"source": "FastAPI", "target": "Pydantic", "description": "依赖", "strength": 9},
            {"source": "FastAPI", "target": "Uvicorn", "description": "运行于", "strength": 8},
        ])

    def _invoke_b(prompt: str) -> str:
        if "Extract all entities" in prompt:
            return json.dumps([
                {"title": "FastAPI", "type": "Product", "description": "Web 框架"},
                {"title": "Pydantic", "type": "Product", "description": "数据校验库"},
                {"title": "SQLAlchemy", "type": "Product", "description": "ORM 框架"},
            ])
        return json.dumps([
            {"source": "FastAPI", "target": "Pydantic", "description": "依赖", "strength": 9},
            {"source": "FastAPI", "target": "SQLAlchemy", "description": "配合", "strength": 7},
        ])

    extract_source_graph(
        db_session,
        knowledge_base_id=kb.id,
        source_id=src_a.id,
        invoke_fn=_invoke_a,
        extraction_mode="two_stage",
        graph_store=store,
    )
    extract_source_graph(
        db_session,
        knowledge_base_id=kb.id,
        source_id=src_b.id,
        invoke_fn=_invoke_b,
        extraction_mode="two_stage",
        graph_store=store,
    )
    db_session.commit()

    # 共现关系 (FastAPI -> Pydantic) 应有来自 A 和 B 的两条证据记录
    shared_rel = db_session.scalar(
        select(KgRelation).where(
            KgRelation.knowledge_base_id == kb.id,
            KgRelation.relation_type == "依赖",
        )
    )
    assert shared_rel is not None
    shared_rel_evs = list(
        db_session.scalars(
            select(KgRelationEvidence).where(KgRelationEvidence.relation_id == shared_rel.id)
        ).all()
    )
    assert len(shared_rel_evs) == 2

    # 撤回文档 A：A 独有的 Uvicorn 与 运行于 应零残留删除；共有 FastAPI/Pydantic 与 B 的边完整保留
    retract_stats = delete_source_graph(
        db_session, knowledge_base_id=kb.id, source_id=src_a.id, graph_store=store
    )
    db_session.commit()
    assert retract_stats["deleted_entities"] == 1
    assert retract_stats["deleted_relations"] == 1

    remaining_names = set(
        db_session.scalars(select(KgEntity.name).where(KgEntity.knowledge_base_id == kb.id)).all()
    )
    assert remaining_names == {"FastAPI", "Pydantic", "SQLAlchemy"}

    # 文档 A 在两张证据表中均应 0 残留
    assert (
        db_session.scalar(
            select(KgEntityEvidence.id).where(KgEntityEvidence.source_id == src_a.id)
        )
        is None
    )
    assert (
        db_session.scalar(
            select(KgRelationEvidence.id).where(KgRelationEvidence.source_id == src_a.id)
        )
        is None
    )

    # 共享关系只剩下文档 B 的 1 条证据
    surviving_rel_evs = list(
        db_session.scalars(
            select(KgRelationEvidence).where(KgRelationEvidence.relation_id == shared_rel.id)
        ).all()
    )
    assert len(surviving_rel_evs) == 1
    assert surviving_rel_evs[0].source_id == src_b.id
    assert surviving_rel_evs[0].chunk_id == chunks_b[0].id

    # 校验 GET /graph 与 graph_search 返回字段契约一致
    overview = get_kb_graph_overview(db_session, knowledge_base_id=kb.id, graph_store=store)
    assert "entities" in overview and "relations" in overview
    assert overview["stats"]["total_entities"] == 3
    assert overview["stats"]["total_relations"] == 2
    for rel in overview["relations"]:
        assert {"id", "source_entity_id", "target_entity_id", "relation_type", "weight"} <= set(rel)

    sub = graph_search(
        db_session,
        knowledge_base_id=kb.id,
        query_terms=["FastAPI"],
        hops=2,
        graph_store=store,
    )
    assert len(sub.entities) == 3
    assert len(sub.relations) == 2
    for rel in sub.relations:
        assert {"id", "source_entity_id", "target_entity_id", "relation_type", "weight"} <= set(rel)
    assert sub.chunk_ids == [chunks_b[0].id]


def test_re_extract_source_graph_is_idempotent_without_duplicate_evidence(
    db_session: Session,
) -> None:
    kb = KnowledgeBase(name="重抽幂等库", created_by="u1")
    db_session.add(kb)
    db_session.flush()
    src, chunks = _seed_source_with_chunks(
        db_session, kb_id=kb.id, filename="dup.md", contents=["Redis 缓存 Session"]
    )

    def _invoke(prompt: str) -> str:
        if "Extract all entities" in prompt:
            return json.dumps([
                {"title": "Redis", "type": "Product", "description": ""},
                {"title": "Session", "type": "Concept", "description": ""},
            ])
        return json.dumps([
            {"source": "Redis", "target": "Session", "description": "缓存", "strength": 8}
        ])

    extract_source_graph(db_session, knowledge_base_id=kb.id, source_id=src.id, invoke_fn=_invoke)
    extract_source_graph(db_session, knowledge_base_id=kb.id, source_id=src.id, invoke_fn=_invoke)
    db_session.commit()

    ent_evs = list(
        db_session.scalars(
            select(KgEntityEvidence).where(KgEntityEvidence.chunk_id == chunks[0].id)
        ).all()
    )
    rel_evs = list(
        db_session.scalars(
            select(KgRelationEvidence).where(KgRelationEvidence.chunk_id == chunks[0].id)
        ).all()
    )
    assert len(ent_evs) == 2
    assert len(rel_evs) == 1

    # 直接调用 extract_graph_two_stage 重复写同一 chunk 也不触发唯一约束错误
    extract_graph_two_stage(
        db_session,
        knowledge_base_id=kb.id,
        chunk_id=chunks[0].id,
        content=chunks[0].content,
        invoke_fn=_invoke,
        source_id=src.id,
    )
    db_session.commit()
    assert len(
        list(
            db_session.scalars(
                select(KgEntityEvidence).where(KgEntityEvidence.chunk_id == chunks[0].id)
            ).all()
        )
    ) == 2


def test_phase4_migration_upgrade_and_downgrade(tmp_path: Path) -> None:
    db_file = tmp_path / "phase4_mig.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    root = Path(__file__).resolve().parents[1]

    cfg = Config(str(root / "alembic.ini"))
    cfg.set_main_option("script_location", str(root / "migrations"))
    cfg.set_main_option("sqlalchemy.url", db_url)

    command.upgrade(cfg, "eb7b23a1319c")
    engine = create_engine(db_url)
    try:
        insp = inspect(engine)
        tables = set(insp.get_table_names())
        src_cols = {c["name"] for c in insp.get_columns("knowledge_source")}
        msg_cols = {c["name"] for c in insp.get_columns("chat_message")}
    finally:
        engine.dispose()

    assert {"kg_entity_evidence", "kg_relation_evidence"} <= tables
    assert {"graph_status", "graph_error"} <= src_cols
    assert "graph_triples" in msg_cols

    command.downgrade(cfg, "-1")
    engine = create_engine(db_url)
    try:
        insp = inspect(engine)
        tables_prev = set(insp.get_table_names())
        src_cols_prev = {c["name"] for c in insp.get_columns("knowledge_source")}
        msg_cols_prev = {c["name"] for c in insp.get_columns("chat_message")}
    finally:
        engine.dispose()

    assert "kg_entity_evidence" not in tables_prev
    assert "kg_relation_evidence" not in tables_prev
    assert "graph_status" not in src_cols_prev
    assert "graph_triples" not in msg_cols_prev

    command.upgrade(cfg, "head")


def test_graph_30pct_sampling_and_test_build_preview_is_readonly(db_session: Session) -> None:
    from backend.app.services.graph_rag import (
        DEFAULT_GRAPH_CHUNK_RATIO,
        compute_chunk_target_count,
        preview_source_graph,
    )
    from backend.app.services.graph_rag.extractor import _sample_chunks_evenly

    assert DEFAULT_GRAPH_CHUNK_RATIO == 0.30
    assert compute_chunk_target_count(0) == 0
    assert compute_chunk_target_count(1) == 1
    assert compute_chunk_target_count(10) == 3
    assert compute_chunk_target_count(147) == 45
    assert compute_chunk_target_count(147, chunk_limit=5) == 5

    kb = KnowledgeBase(name="30%抽样测试库", created_by="u1")
    db_session.add(kb)
    db_session.flush()
    src = KnowledgeSource(
        knowledge_base_id=kb.id,
        filename="manual.pdf",
        source_sha256="c" * 64,
        artifact_path="manual",
        status="ready",
    )
    db_session.add(src)
    db_session.flush()
    chunks = []
    for i in range(10):
        ch = KnowledgeChunk(
            source_id=src.id,
            sequence=i,
            start_offset=i * 100,
            end_offset=(i + 1) * 100,
            content=f"章节 {i}：ESP32-S3 开发板支持 GPIO、PWM、SPI、I2C 等外设接口。" * 4,
            chunk_role="child",
        )
        db_session.add(ch)
        chunks.append(ch)
    db_session.commit()

    sampled = _sample_chunks_evenly(chunks, 3)
    assert [c.sequence for c in sampled] == [0, 4, 9]

    def _fake_invoke(prompt: str) -> str:
        if "Extract all entities" in prompt:
            return json.dumps([
                {"title": "ESP32-S3", "type": "Product", "description": "Wi-Fi/BLE MCU"},
                {"title": "GPIO", "type": "Concept", "description": "通用输入输出"},
            ])
        return json.dumps([
            {"source": "ESP32-S3", "target": "GPIO", "description": "支持", "strength": 8}
        ])

    preview = preview_source_graph(
        db_session,
        knowledge_base_id=kb.id,
        source_id=src.id,
        invoke_fn=_fake_invoke,
        sample_chunks=3,
        chunk_ratio=0.30,
        extraction_mode="two_stage",
    )
    assert preview["total_chunks"] == 10
    assert preview["full_build_chunks"] == 3
    assert preview["chunks_processed"] == 3
    assert len(preview["entities"]) == 2  # type: ignore[arg-type]
    assert len(preview["relations"]) == 3  # type: ignore[arg-type]
    # 只读预览不得写入 kg_entity / kg_relation
    assert db_session.query(KgEntity).filter_by(knowledge_base_id=kb.id).count() == 0
    assert db_session.query(KgRelation).filter_by(knowledge_base_id=kb.id).count() == 0
