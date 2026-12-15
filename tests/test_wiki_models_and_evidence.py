"""Extension-2 单元测试：Auto-Wiki 模型、证据索引同步、删源/重解析标脏与级联清理。"""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from backend.app.services.ingestion.pipeline import stage_kb_source
from backend.app.services.kb_pipeline import delete_kb_source
from backend.app.services.wiki import (
    create_page,
    load_page_evidence_chunks,
    mark_wiki_stale_for_source,
    sync_page_evidence,
)
from backend.db.graph_models import KgEntity
from backend.db.knowledge_models import KnowledgeBase, KnowledgeChunk, KnowledgeSource
from backend.db.models import Tenant, User
from backend.db.wiki_models import WikiPage, WikiPageEvidence
from tests.conftest import make_test_settings


def _seed_kb_and_sources(db_session: Session):
    tenant = Tenant(name="wiki-ev-tenant", is_active=True)
    db_session.add(tenant)
    db_session.flush()
    user = User(username="wiki_ev_owner", hashed_password="x", tenant_id=tenant.id)
    db_session.add(user)
    db_session.flush()

    kb1 = KnowledgeBase(
        tenant_id=tenant.id,
        name="Wiki 主库",
        created_by=user.id,
        retrieval_config={"wiki_enabled": True},
    )
    kb2 = KnowledgeBase(
        tenant_id=tenant.id,
        name="隔离库",
        created_by=user.id,
    )
    db_session.add_all([kb1, kb2])
    db_session.flush()

    src_a = KnowledgeSource(
        knowledge_base_id=kb1.id,
        filename="a.md",
        source_sha256="a" * 64,
        artifact_path="a",
        status="ready",
    )
    src_b = KnowledgeSource(
        knowledge_base_id=kb1.id,
        filename="b.md",
        source_sha256="b" * 64,
        artifact_path="b",
        status="ready",
    )
    src_pending = KnowledgeSource(
        knowledge_base_id=kb1.id,
        filename="pending.md",
        source_sha256="c" * 64,
        artifact_path="c",
        status="processing",
    )
    src_other_kb = KnowledgeSource(
        knowledge_base_id=kb2.id,
        filename="other.md",
        source_sha256="d" * 64,
        artifact_path="d",
        status="ready",
    )
    db_session.add_all([src_a, src_b, src_pending, src_other_kb])
    db_session.flush()

    c_a = KnowledgeChunk(
        source_id=src_a.id,
        sequence=1,
        start_offset=0,
        end_offset=20,
        content="文档 A 原文关键条款：支持混合检索与图谱探索。",
        chunk_role="child",
        page=1,
    )
    c_b = KnowledgeChunk(
        source_id=src_b.id,
        sequence=1,
        start_offset=0,
        end_offset=20,
        content="文档 B 原文关键条款：零网络离线测试保证质量。",
        chunk_role="child",
        page=2,
    )
    c_pending = KnowledgeChunk(
        source_id=src_pending.id,
        sequence=1,
        start_offset=0,
        end_offset=10,
        content="未就绪文档切片",
        chunk_role="child",
        page=1,
    )
    c_other = KnowledgeChunk(
        source_id=src_other_kb.id,
        sequence=1,
        start_offset=0,
        end_offset=10,
        content="跨库隔离切片",
        chunk_role="child",
        page=1,
    )
    db_session.add_all([c_a, c_b, c_pending, c_other])
    db_session.flush()

    ent = KgEntity(knowledge_base_id=kb1.id, name="混合检索", entity_type="Concept")
    db_session.add(ent)
    db_session.flush()
    return kb1, kb2, src_a, src_b, c_a, c_b, c_pending, c_other, ent


def test_wiki_tables_present_and_evidence_scoping(db_session: Session):
    inspector = inspect(db_session.get_bind())
    tables = set(inspector.get_table_names())
    assert {"wiki_folder", "wiki_page", "wiki_page_revision", "wiki_page_evidence"} <= tables

    kb1, _kb2, _src_a, _src_b, c_a, _c_b, c_pending, c_other, ent = _seed_kb_and_sources(
        db_session
    )
    page = create_page(
        db_session,
        knowledge_base_id=kb1.id,
        title="混合检索架构",
        content="详细阐述 [[graphrag]] 与向量结合。",
        edit_source="pipeline",
        status="published",
    )

    inserted = sync_page_evidence(
        db_session,
        knowledge_base_id=kb1.id,
        page_id=page.id,
        chunk_ids=[c_a.id, c_pending.id, c_other.id],
        default_entity_id=ent.id,
    )
    # 仅允许绑定同 KB 且 status=='ready' 的切片，跨库及未就绪切片应被自动过滤
    assert inserted == 1
    ev_chunks = load_page_evidence_chunks(
        db_session, knowledge_base_id=kb1.id, page_id=page.id
    )
    assert [row["chunk_id"] for row in ev_chunks] == [c_a.id]


def test_delete_source_and_force_reparse_mark_only_affected_pages_stale(
    db_session: Session, tmp_path: Path
):
    kb1, _kb2, src_a, src_b, c_a, c_b, _cp, _co, _ent = _seed_kb_and_sources(db_session)
    settings = make_test_settings(kb_asset_dir=tmp_path)

    page_a = create_page(
        db_session,
        knowledge_base_id=kb1.id,
        title="词条 A",
        content="依赖文档 A。",
        edit_source="pipeline",
        status="published",
        chunk_ids=[c_a.id],
    )
    page_b = create_page(
        db_session,
        knowledge_base_id=kb1.id,
        title="词条 B",
        content="仅依赖文档 B。",
        edit_source="pipeline",
        status="published",
        chunk_ids=[c_b.id],
    )
    db_session.commit()

    # 1. force_reparse 同 sha256 文档 b -> 应仅标脏 page_b，不影响 page_a
    raw_b = b"doc b content for reparse"
    import hashlib

    src_b.source_sha256 = hashlib.sha256(raw_b).hexdigest()
    db_session.flush()
    re_src, should_process = stage_kb_source(
        db_session,
        knowledge_base_id=kb1.id,
        filename="b.md",
        content=raw_b,
        settings=settings,
        asset_root=tmp_path,
        force_reparse=True,
    )
    assert should_process is True
    assert re_src.id == src_b.id
    db_session.refresh(page_a)
    db_session.refresh(page_b)
    assert page_b.status == "stale"
    assert page_a.status == "published"
    assert (
        db_session.scalar(
            select(WikiPageEvidence).where(WikiPageEvidence.page_id == page_b.id)
        )
        is None
    )

    # 2. 删除 src_a -> 应精准标脏 page_a 并清空对应证据行
    deleted = delete_kb_source(
        db_session,
        knowledge_base_id=kb1.id,
        source_id=src_a.id,
        settings=settings,
    )
    assert deleted is True
    db_session.refresh(page_a)
    assert page_a.status == "stale"
    assert (
        db_session.scalar(
            select(WikiPageEvidence).where(WikiPageEvidence.source_id == src_a.id)
        )
        is None
    )

    # 3. 验证直接调用 mark_wiki_stale_for_source 对无绑定来源幂等
    assert (
        mark_wiki_stale_for_source(
            db_session,
            knowledge_base_id=kb1.id,
            source_id="non-existent",
            purge_evidence=True,
        )
        == []
    )
    assert db_session.scalar(select(WikiPage).where(WikiPage.id == page_a.id)) is not None
