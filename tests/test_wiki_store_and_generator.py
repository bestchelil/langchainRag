"""Extension-2 单元测试：Wiki 版本控制/保护机制、两阶段生成、内链健康度与不阻塞入库。"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping, Sequence
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.services import kb_pipeline
from backend.app.services.wiki import (
    WikiConflictError,
    WikiShrinkGuardError,
    build_wiki_graph,
    compute_wiki_health,
    create_page,
    delete_folder,
    diff_revisions,
    edit_page,
    ensure_folder_chain,
    ingest_kb_wiki,
    list_revisions,
    move_page_to_folder,
    publish_page,
    repair_wiki_links,
    rollback_page,
)
from backend.app.services.wiki import tasks as wiki_tasks
from backend.db.graph_models import KgEntity, KgEntityEvidence, KgRelation
from backend.db.knowledge_models import KnowledgeBase, KnowledgeChunk, KnowledgeSource
from backend.db.models import Tenant, User
from tests.conftest import make_test_settings


class _FakeWikiLLM:
    """离线测试用 LLM，可按提示词关键词注入单页异常。"""

    def __init__(self, *, fail_keyword: str | None = None) -> None:
        self.fail_keyword = fail_keyword
        self.calls: list[str] = []

    def generate(
        self,
        messages: Sequence[Mapping[str, str]],
    ) -> str:
        prompt = messages[-1]["content"]
        self.calls.append(prompt)
        if self.fail_keyword and f"《{self.fail_keyword}》" in prompt:
            raise RuntimeError("simulated rate limit")
        title = "生成的词条"
        if "《" in prompt and "》" in prompt:
            title = prompt.split("《", 1)[1].split("》", 1)[0]
        body = (
            f"# {title}\n\n"
            "这是由离线 Mock LLM 综合文档切片与图谱关系提炼的详实词条内容，"
            "其中深入解释了 GraphRAG 实体抽取与混合检索协同架构。" * 4
        )
        return json.dumps(
            {
                "title": title,
                "summary": f"{title} 的自动摘要。",
                "aliases": [f"{title}别名"],
                "content": body,
            },
            ensure_ascii=False,
        )

    def stream(self, messages: Sequence[Mapping[str, str]]) -> Iterator[str]:
        yield self.generate(messages)


def _setup_rich_kb(db_session: Session):
    tenant = Tenant(name="wiki-gen-tenant", is_active=True)
    db_session.add(tenant)
    db_session.flush()
    user = User(username="wiki_gen_owner", hashed_password="x", tenant_id=tenant.id)
    db_session.add(user)
    db_session.flush()
    kb = KnowledgeBase(
        tenant_id=tenant.id,
        name="企业技术百科",
        created_by=user.id,
        retrieval_config={"wiki_enabled": True, "wiki_auto_sync": True},
    )
    db_session.add(kb)
    db_session.flush()

    src = KnowledgeSource(
        knowledge_base_id=kb.id,
        filename="rag_arch.md",
        source_sha256="e" * 64,
        artifact_path="rag_arch",
        status="ready",
    )
    db_session.add(src)
    db_session.flush()

    c1 = KnowledgeChunk(
        source_id=src.id,
        sequence=1,
        start_offset=0,
        end_offset=50,
        content="GraphRAG 结合知识图谱实体关系与向量召回提升多跳问答准确度。",
        chunk_role="child",
        page=1,
    )
    c2 = KnowledgeChunk(
        source_id=src.id,
        sequence=2,
        start_offset=51,
        end_offset=100,
        content="混合检索同时执行 Milvus 向量相似度与 BM25 稀疏打分。",
        chunk_role="child",
        page=2,
    )
    db_session.add_all([c1, c2])
    db_session.flush()

    e1 = KgEntity(
        knowledge_base_id=kb.id,
        name="GraphRAG",
        entity_type="Architecture",
        description="基于图谱增强的多跳检索方案",
    )
    e2 = KgEntity(
        knowledge_base_id=kb.id,
        name="混合检索",
        entity_type="Component",
        description="向量与 BM25 融合召回模块",
    )
    db_session.add_all([e1, e2])
    db_session.flush()

    db_session.add_all(
        [
            KgEntityEvidence(
                knowledge_base_id=kb.id,
                entity_id=e1.id,
                source_id=src.id,
                chunk_id=c1.id,
            ),
            KgEntityEvidence(
                knowledge_base_id=kb.id,
                entity_id=e2.id,
                source_id=src.id,
                chunk_id=c2.id,
            ),
            KgRelation(
                knowledge_base_id=kb.id,
                source_entity_id=e1.id,
                target_entity_id=e2.id,
                relation_type="DEPENDS_ON",
                weight=0.9,
            ),
        ]
    )
    db_session.commit()
    return kb, src, c1, e1, e2


def test_store_versioning_optimistic_lock_shrink_guard_and_folders(db_session: Session):
    kb, _src, c1, _e1, _e2 = _setup_rich_kb(db_session)

    # 1. 目录 3 级深度约束
    with pytest.raises(ValueError):
        ensure_folder_chain(db_session, knowledge_base_id=kb.id, path_labels=["A", "B", "C", "D"])
    leaf = ensure_folder_chain(
        db_session, knowledge_base_id=kb.id, path_labels=["架构", "检索", "图谱"]
    )
    assert leaf.depth == 3

    # 2. 创建、编辑、发布、Diff、回滚与乐观锁 409
    long_content = "第一版详实架构文档正文内容。" * 35  # > 300 字符触发 shrink guard
    page = create_page(
        db_session,
        knowledge_base_id=kb.id,
        title="GraphRAG 指南",
        content=long_content,
        edit_source="pipeline",
        status="draft",
        folder_id=leaf.id,
        chunk_ids=[c1.id],
    )
    assert page.version == 1
    assert page.human_edited is False

    # pipeline 缩水写入 (<35% 且 >=300 字) 触发 ShrinkGuard
    with pytest.raises(WikiShrinkGuardError):
        edit_page(
            db_session,
            knowledge_base_id=kb.id,
            page_id=page.id,
            expected_version=1,
            title="GraphRAG 指南",
            content="极短缩水正文",
            edit_source="pipeline",
        )

    # 人工编辑放行并打上 human_edited=True 标记
    page = edit_page(
        db_session,
        knowledge_base_id=kb.id,
        page_id=page.id,
        expected_version=1,
        title="GraphRAG 精修指南",
        content=long_content + "\n\n新增人工精修章节。",
        edit_source="human",
    )
    assert page.version == 2
    assert page.human_edited is True

    # 错误 expected_version 触发 409 乐观锁
    with pytest.raises(WikiConflictError):
        publish_page(db_session, knowledge_base_id=kb.id, page_id=page.id, expected_version=1)

    page = publish_page(db_session, knowledge_base_id=kb.id, page_id=page.id, expected_version=2)
    assert page.status == "published"
    assert page.published_version == 2
    assert page.version == 2
    assert len(list_revisions(db_session, knowledge_base_id=kb.id, page_id=page.id)) == 2

    diff_txt = diff_revisions(
        db_session,
        knowledge_base_id=kb.id,
        page_id=page.id,
        from_version=1,
        to_version=2,
    )
    assert "+新增人工精修章节" in diff_txt

    rolled = rollback_page(
        db_session,
        knowledge_base_id=kb.id,
        page_id=page.id,
        expected_version=2,
        target_version=1,
    )
    assert rolled.version == 3
    assert rolled.title == "GraphRAG 指南"

    # 删除目录仅置空页面 folder_id，不级联误删页面正文
    assert delete_folder(db_session, knowledge_base_id=kb.id, folder_id=leaf.id) is True
    db_session.refresh(rolled)
    assert rolled.folder_id is None

    # 移动页面回新目录
    top_folder = ensure_folder_chain(db_session, knowledge_base_id=kb.id, path_labels=["总目录"])
    moved = move_page_to_folder(
        db_session, knowledge_base_id=kb.id, slug=rolled.slug, folder_id=top_folder.id
    )
    assert moved.category_path == ["总目录"]


def test_ingest_protects_human_edited_and_isolates_page_failures(db_session: Session):
    kb, src, c1, _e1, _e2 = _setup_rich_kb(db_session)

    # 预置一个与实体同名且被人类精修过的页面（slug == 'graphrag'）
    human_page = create_page(
        db_session,
        knowledge_base_id=kb.id,
        slug="graphrag",
        title="人工精修 GraphRAG",
        content="人类专家编写的权威结论，严禁自动覆盖。",
        edit_source="human",
        status="published",
        chunk_ids=[c1.id],
    )
    db_session.commit()

    # 注入单页故障到混合检索实体；summary 页面和 index 页面应正常生成并收敛
    llm = _FakeWikiLLM(fail_keyword="混合检索")
    stats = ingest_kb_wiki(
        db_session,
        knowledge_base_id=kb.id,
        llm=llm,
        source_ids=[src.id],
        granularity="standard",
    )
    db_session.commit()

    assert stats.skipped_human_edited == 1
    assert stats.failed_pages == 1
    assert stats.created_pages >= 2  # summary + kb-index

    db_session.refresh(human_page)
    assert human_page.content == "人类专家编写的权威结论，严禁自动覆盖。"
    assert human_page.status == "stale"

    # 全量无故障生成并检查内链 + Lint + Graph
    stats2 = ingest_kb_wiki(
        db_session,
        knowledge_base_id=kb.id,
        llm=_FakeWikiLLM(),
        granularity="standard",
    )
    assert stats2.failed_pages == 0
    broken_page = create_page(
        db_session,
        knowledge_base_id=kb.id,
        slug="has-broken",
        title="含断链页",
        content="测试引用不存在词条 [[ghost-slug]] 与正常 [[graphrag]]。",
        edit_source="human",
        status="published",
    )
    health = compute_wiki_health(db_session, knowledge_base_id=kb.id)
    assert any(item["target"] == "ghost-slug" for item in health["broken_links"])

    removed, repaired_health = repair_wiki_links(db_session, knowledge_base_id=kb.id)
    assert removed >= 1
    assert repaired_health["broken_links"] == []
    db_session.refresh(broken_page)
    assert "[[ghost-slug]]" not in broken_page.content
    assert "[[graphrag]]" in broken_page.content

    full_graph = build_wiki_graph(db_session, knowledge_base_id=kb.id, mode="full")
    assert len(full_graph["nodes"]) >= 3
    local_graph = build_wiki_graph(
        db_session, knowledge_base_id=kb.id, mode="local", center="kb-index", depth=1
    )
    assert any(n["slug"] == "kb-index" for n in local_graph["nodes"])


def test_wiki_enqueue_failure_never_blocks_source_ready(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
):
    kb, src, _c1, _e1, _e2 = _setup_rich_kb(db_session)
    src.status = "processing"
    db_session.commit()

    class _SessionCtx:
        def __enter__(self) -> Session:
            return db_session

        def __exit__(self, *_args: Any) -> None:
            return None

    settings = make_test_settings(kb_default_wiki_enabled=True)
    monkeypatch.setattr(kb_pipeline, "get_settings", lambda: settings)
    monkeypatch.setattr(kb_pipeline, "get_session_factory", lambda: (lambda: _SessionCtx()))
    monkeypatch.setattr(
        kb_pipeline,
        "run_kb_source_pipeline",
        lambda session, **_kw: _mark_ready_helper(session, src.id),
    )

    def _boom_delay(*_args: Any, **_kwargs: Any):
        raise ConnectionError("redis broker unavailable")

    monkeypatch.setattr(wiki_tasks.sync_kb_wiki_task, "delay", _boom_delay)

    result = kb_pipeline.process_kb_source_task(kb.id, src.id)
    assert result["status"] == "ready"
    db_session.refresh(src)
    assert src.status == "ready"

    # 直接验证 sync_kb_wiki_task 无外部 LLM Key 降级异步执行闭环
    offline_settings = make_test_settings(deepseek_api_key="")
    monkeypatch.setattr(wiki_tasks, "get_settings", lambda: offline_settings)
    monkeypatch.setattr(wiki_tasks, "get_session_factory", lambda: (lambda: _SessionCtx()))
    task_res = wiki_tasks.sync_kb_wiki_task(kb.id, src.id, False)
    assert task_res["status"] == "ok"
    assert task_res["created_pages"] >= 2


def _mark_ready_helper(session: Session, source_id: str) -> dict[str, Any]:
    src = session.scalar(select(KnowledgeSource).where(KnowledgeSource.id == source_id))
    assert src is not None
    src.status = "ready"
    session.flush()
    return {"source_id": source_id, "status": "ready"}
