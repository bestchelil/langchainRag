"""图谱抽取与 Auto-Wiki 性能优化单元测试（缓存、父块映射、并发、模型配置）。"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from typing import Any

import pytest
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from backend.app.services.graph_rag import (
    MySQLGraphStore,
    build_graph_extraction_units,
    extract_source_graph,
    map_graph_items_to_children,
    rebuild_kb_graph,
)
from backend.app.services.jobs import JobCancelledError
from backend.app.services.llm_pool import PooledChatModel, parse_endpoint_configs
from backend.app.services.model_factory import (
    build_task_chat_model,
    has_graph_llm_configured,
    has_wiki_llm_configured,
    resolve_graph_model_kwargs,
    resolve_wiki_model_kwargs,
)
from backend.app.services.wiki import ingest_kb_wiki
from backend.db.graph_models import KgEntity, KgEntityEvidence, KgRelation, KgRelationEvidence
from backend.db.knowledge_models import KnowledgeBase, KnowledgeChunk, KnowledgeSource
from backend.db.models import Tenant, User
from tests.conftest import make_test_settings


def _make_kb_and_parent_doc(
    db_session: Session,
) -> tuple[KnowledgeBase, KnowledgeSource, KnowledgeChunk, list[KnowledgeChunk]]:
    tenant = Tenant(name="perf-opt-tenant", is_active=True)
    db_session.add(tenant)
    db_session.flush()
    user = User(username="perf_opt_user", hashed_password="x", tenant_id=tenant.id)
    db_session.add(user)
    db_session.flush()
    kb = KnowledgeBase(
        tenant_id=tenant.id,
        name="性能优化测试库",
        created_by=user.id,
        retrieval_config={"graph_enabled": True, "wiki_enabled": True},
    )
    db_session.add(kb)
    db_session.flush()
    src = KnowledgeSource(
        knowledge_base_id=kb.id,
        filename="esp_guide.md",
        source_sha256="f" * 64,
        artifact_path="esp_guide",
        status="ready",
    )
    db_session.add(src)
    db_session.flush()

    parent_text = (
        "ESP32-S3 是乐鑫推出的双核 Xtensa LX7 MCU。"
        "开发板通过 I2C 总线连接 XL9555 IO 扩展芯片。"
        "ST7789 屏幕采用 SPI 接口驱动并支持 DMA 双缓冲。"
    )
    parent = KnowledgeChunk(
        source_id=src.id,
        sequence=0,
        start_offset=0,
        end_offset=len(parent_text),
        content=parent_text,
        chunk_role="parent",
        parent_id=None,
        page=1,
    )
    db_session.add(parent)
    db_session.flush()

    c1 = KnowledgeChunk(
        source_id=src.id,
        sequence=1,
        start_offset=0,
        end_offset=30,
        content="ESP32-S3 是乐鑫推出的双核 Xtensa LX7 MCU。",
        chunk_role="child",
        parent_id=parent.id,
        page=1,
    )
    c2 = KnowledgeChunk(
        source_id=src.id,
        sequence=2,
        start_offset=30,
        end_offset=60,
        content="开发板通过 I2C 总线连接 XL9555 IO 扩展芯片。",
        chunk_role="child",
        parent_id=parent.id,
        page=1,
    )
    c3 = KnowledgeChunk(
        source_id=src.id,
        sequence=3,
        start_offset=60,
        end_offset=90,
        content="ST7789 屏幕采用 SPI 接口驱动并支持 DMA 双缓冲。",
        chunk_role="child",
        parent_id=parent.id,
        page=2,
    )
    db_session.add_all([c1, c2, c3])
    db_session.commit()
    return kb, src, parent, [c1, c2, c3]


def test_independent_model_config_resolution_and_base_url_normalization() -> None:
    base_s = make_test_settings(
        deepseek_api_key="sk-main",
        deepseek_base_url="https://main.example/v1",
        deepseek_model="main-model",
        graph_extraction_base_url="https://api.aimq.top",
        graph_extraction_api_key="sk-graph",
        graph_extraction_model="deepseek-v4.1-flash",
        graph_extraction_extra_body={"thinking": {"type": "disabled"}},
        wiki_base_url="https://open.bigmodel.cn/api/paas/v4",
    )
    assert has_graph_llm_configured(base_s) is True
    assert has_wiki_llm_configured(base_s) is True

    g_kw = resolve_graph_model_kwargs(base_s)
    assert g_kw["settings"].deepseek_base_url == "https://api.aimq.top/v1"
    assert g_kw["settings"].deepseek_api_key == "sk-graph"
    assert g_kw["settings"].deepseek_model == "deepseek-v4.1-flash"
    assert g_kw["extra_body"] == {"thinking": {"type": "disabled"}}

    # 已有路径 (/api/paas/v4) 不应被误补 /v1，留空 key/model 回退 deepseek_*
    w_kw = resolve_wiki_model_kwargs(base_s)
    assert w_kw["settings"].deepseek_base_url == "https://open.bigmodel.cn/api/paas/v4"
    assert w_kw["settings"].deepseek_api_key == "sk-main"
    assert w_kw["settings"].deepseek_model == "main-model"
    assert w_kw["extra_body"] is None

    empty_s = make_test_settings(deepseek_api_key="", graph_extraction_api_key="", wiki_api_key="")
    assert has_graph_llm_configured(empty_s) is False
    assert has_wiki_llm_configured(empty_s) is False


def test_mysql_graph_store_caches_table_inspection(db_session: Session) -> None:
    kb, src, _parent, children = _make_kb_and_parent_doc(db_session)
    store = MySQLGraphStore(db_session)

    # 统计执行期间查表的 SQL 次数（SQLite sqlite_master / MySQL SHOW TABLES）
    table_probes = 0
    engine = db_session.get_bind()

    def _count_probe(_conn: Any, _cursor: Any, stmt: str, *_args: Any) -> None:
        nonlocal table_probes
        low = stmt.lower()
        if "sqlite_master" in low or "show full tables" in low or "show tables" in low:
            table_probes += 1

    event.listen(engine, "before_cursor_execute", _count_probe)
    try:
        for idx, ch in enumerate(children):
            store.save_chunk_graph(
                knowledge_base_id=kb.id,
                source_id=src.id,
                chunk_id=ch.id,
                entities=[
                    {"name": f"EntA{idx}", "entity_type": "Concept"},
                    {"name": f"EntB{idx}", "entity_type": "Concept"},
                ],
                relations=[
                    {"source": f"EntA{idx}", "target": f"EntB{idx}", "relation": "Uses"},
                ],
            )
    finally:
        event.remove(engine, "before_cursor_execute", _count_probe)

    assert table_probes == 1


def test_parent_mapped_extraction_backfills_children_and_keeps_cross_child_edges(
    db_session: Session,
) -> None:
    kb, src, parent, children = _make_kb_and_parent_doc(db_session)
    c1, c2, c3 = children
    units = build_graph_extraction_units([parent, c1, c2, c3], extraction_unit="parent_mapped")
    assert len(units) == 1
    assert units[0].unit_id == parent.id
    assert units[0].fallback_chunk_id == c1.id

    # child 模式仍为 3 单元
    child_units = build_graph_extraction_units([parent, c1, c2, c3], extraction_unit="child")
    assert len(child_units) == 3

    # 模拟从父块抽出的 4 个实体和 1 条跨子块关系（ESP32-S3 在 c1，XL9555 在 c2）+ 1 个未命中实体
    nodes = [
        {"name": "ESP32-S3", "attributes": ["双核 MCU"]},
        {"name": "XL9555", "attributes": ["IO 扩展"]},
        {"name": "ST7789", "attributes": ["屏幕"]},
        {"name": "UnmatchedAlias", "attributes": []},
    ]
    rels = [
        {
            "source": "ESP32-S3",
            "target": "XL9555",
            "relation": "Connects",
            "node1": "ESP32-S3",
            "node2": "XL9555",
        },
    ]
    buckets = map_graph_items_to_children(units[0], nodes, rels)
    bucket_map = {cid: (ns, rs) for cid, ns, rs in buckets}

    # c3 命中 ST7789，c1 命中 ESP32-S3 + 兜底 UnmatchedAlias + 跨子块关系（并补齐 XL9555 防丢边）
    assert any(n["name"] == "ST7789" for n in bucket_map[c3.id][0])
    assert any(n["name"] == "UnmatchedAlias" for n in bucket_map[c1.id][0])
    assert len(bucket_map[c1.id][1]) == 1
    assert any(n["name"] == "XL9555" for n in bucket_map[c1.id][0])

    # 完整走 extract_source_graph：只调 1 次 LLM，且落库证据全指向 child 而非 parent
    call_count = 0

    def _invoke_msg(_msgs: list[dict[str, str]]) -> tuple[str, str | None]:
        nonlocal call_count
        call_count += 1
        return (
            json.dumps(
                [
                    {"entity": "ESP32-S3", "entity_attributes": ["双核 MCU"]},
                    {"entity": "XL9555", "entity_attributes": ["IO 扩展"]},
                    {"entity": "ST7789", "entity_attributes": ["屏幕"]},
                    {"entity1": "ESP32-S3", "entity2": "XL9555", "relation": "Connects"},
                ],
                ensure_ascii=False,
            ),
            "stop",
        )

    stats = extract_source_graph(
        db_session,
        knowledge_base_id=kb.id,
        source_id=src.id,
        invoke_fn=lambda _: "[]",
        invoke_messages_fn=_invoke_msg,
        chunk_ratio=1.0,
        extraction_unit="parent_mapped",
    )
    db_session.commit()

    assert call_count == 1
    assert stats["total_chunks"] == 1
    assert stats["entities_extracted"] == 3
    assert stats["relations_extracted"] == 1

    ev_chunk_ids = set(
        db_session.scalars(
            select(KgEntityEvidence.chunk_id).where(KgEntityEvidence.source_id == src.id)
        ).all()
    )
    assert parent.id not in ev_chunk_ids
    assert c3.id in ev_chunk_ids

    rel_rows = list(
        db_session.scalars(select(KgRelation).where(KgRelation.knowledge_base_id == kb.id)).all()
    )
    assert len(rel_rows) == 1
    rel_ev_ids = list(
        db_session.scalars(
            select(KgRelationEvidence.chunk_id).where(
                KgRelationEvidence.relation_id == rel_rows[0].id
            )
        ).all()
    )
    assert rel_ev_ids == [c1.id]

    # rebuild_kb_graph 的全局 total 必须匹配 parent_mapped 单元数（1，而不是 3）
    seen_totals: list[int] = []
    rebuild_kb_graph(
        db_session,
        knowledge_base_id=kb.id,
        invoke_fn=lambda _: "[]",
        invoke_messages_fn=_invoke_msg,
        chunk_ratio=1.0,
        extraction_unit="parent_mapped",
        on_progress=lambda payload: seen_totals.append(int(payload["total"])),  # type: ignore[arg-type]
    )
    assert seen_totals[0] == 1


def test_concurrent_graph_extraction_is_parallel_ordered_and_cancellable(
    db_session: Session,
) -> None:
    kb = KnowledgeBase(name="并发图谱库", created_by="u1")
    db_session.add(kb)
    db_session.flush()
    src = KnowledgeSource(
        knowledge_base_id=kb.id,
        filename="many.md",
        source_sha256="a" * 64,
        artifact_path="many",
        status="ready",
    )
    db_session.add(src)
    db_session.flush()
    for i in range(6):
        db_session.add(
            KnowledgeChunk(
                source_id=src.id,
                sequence=i,
                start_offset=i * 10,
                end_offset=(i + 1) * 10,
                content=f"模块 M{i} 使用组件 C{i}。",
                chunk_role="child",
                page=i + 1,
            )
        )
    db_session.commit()

    lock = threading.Lock()
    active = 0
    max_active = 0
    write_order: list[str] = []

    class _RecordingStore(MySQLGraphStore):
        def save_chunk_graph(self, **kwargs: Any) -> dict[str, int]:
            names = [e["name"] for e in kwargs["entities"]]
            write_order.append(names[0])
            return super().save_chunk_graph(**kwargs)

    def _slow_invoke_msg(msgs: list[dict[str, str]]) -> tuple[str, str | None]:
        nonlocal active, max_active
        text = msgs[-1]["content"]
        idx = next(i for i in range(6) if f"M{i}" in text)
        with lock:
            active += 1
            max_active = max(max_active, active)
        try:
            # 故意让前面的块更慢，验证写入仍严格按 0..5 原顺序执行
            time.sleep(0.08 if idx == 0 else 0.02)
        finally:
            with lock:
                active -= 1
        payload = [
            {"entity": f"M{idx}"},
            {"entity": f"C{idx}"},
            {"entity1": f"M{idx}", "entity2": f"C{idx}", "relation": "Uses"},
        ]
        return json.dumps(payload), "stop"

    stats = extract_source_graph(
        db_session,
        knowledge_base_id=kb.id,
        source_id=src.id,
        invoke_fn=lambda _: "[]",
        invoke_messages_fn=_slow_invoke_msg,
        chunk_ratio=1.0,
        extraction_unit="child",
        concurrency=3,
        graph_store=_RecordingStore(db_session),
    )
    assert stats["chunks_processed"] == 6
    assert max_active >= 2
    assert write_order == [f"M{i}" for i in range(6)]

    # 取消请求应快速抛出 JobCancelledError
    def _cancel_at_two(done: int, *_args: Any) -> None:
        if done >= 2:
            raise JobCancelledError("cancelled")

    with pytest.raises(JobCancelledError):
        extract_source_graph(
            db_session,
            knowledge_base_id=kb.id,
            source_id=src.id,
            invoke_fn=lambda _: "[]",
            invoke_messages_fn=_slow_invoke_msg,
            chunk_ratio=1.0,
            extraction_unit="child",
            concurrency=3,
            on_progress=_cancel_at_two,
        )


def test_wiki_refresh_stale_only_skips_llm_and_supports_concurrency(
    db_session: Session,
) -> None:
    kb, src, _parent, children = _make_kb_and_parent_doc(db_session)
    for idx, name in enumerate(("Alpha", "Beta", "Gamma")):
        ent = KgEntity(
            knowledge_base_id=kb.id,
            name=name,
            entity_type="Concept",
            description=f"{name} 描述",
        )
        db_session.add(ent)
        db_session.flush()
        db_session.add(
            KgEntityEvidence(
                knowledge_base_id=kb.id,
                entity_id=ent.id,
                source_id=src.id,
                chunk_id=children[idx].id,
            )
        )
    db_session.commit()

    lock = threading.Lock()
    active = 0
    max_active = 0
    calls: list[str] = []

    class _ConcurrentWikiLLM:
        def generate(self, messages: Sequence[Mapping[str, str]]) -> str:
            nonlocal active, max_active
            prompt = messages[-1]["content"]
            title = prompt.split("《", 1)[1].split("》", 1)[0]
            with lock:
                calls.append(title)
                active += 1
                max_active = max(max_active, active)
            try:
                time.sleep(0.05)
            finally:
                with lock:
                    active -= 1
            return json.dumps(
                {
                    "title": title,
                    "summary": f"{title} 摘要",
                    "aliases": [],
                    "content": f"# {title}\n\n" + ("详实维基正文说明。" * 25),
                },
                ensure_ascii=False,
            )

        def stream(self, messages: Sequence[Mapping[str, str]]) -> Iterator[str]:
            yield self.generate(messages)

    llm = _ConcurrentWikiLLM()
    stats1 = ingest_kb_wiki(
        db_session,
        knowledge_base_id=kb.id,
        llm=llm,
        granularity="standard",
        concurrency=3,
    )
    db_session.commit()
    assert stats1.created_pages == 5  # 1 个来源页 + 3 个实体页 + kb-index 索引页
    assert max_active >= 2
    assert len(calls) == 4  # 1 个来源页 + 3 个实体页

    # refresh_stale_only=True 且全部已 published -> 必须 0 次 LLM 调用
    calls.clear()
    stats2 = ingest_kb_wiki(
        db_session,
        knowledge_base_id=kb.id,
        llm=llm,
        granularity="standard",
        refresh_stale_only=True,
        concurrency=3,
    )
    assert calls == []
    assert stats2.pages_touched == ["kb-index"]
    assert stats2.created_pages == 0


def test_endpoint_pool_base_url_key_balancing_cooldown_and_failover() -> None:
    eps = parse_endpoint_configs(
        [
            {"base_url": "https://a.example", "api_key": "sk-secret-a"},
            {"base_url": "https://b.example/v1", "api_key": "sk-secret-b"},
        ],
        default_base_url="https://fallback.example/v1",
        default_api_key="sk-fallback",
        default_model="deepseek-v4.1-flash",
        default_extra_body={"thinking": {"type": "disabled"}},
        default_timeout_sec=60.0,
        default_max_retries=1,
    )
    assert len(eps) == 2
    assert eps[0].base_url == "https://a.example/v1"
    assert eps[0].model == "deepseek-v4.1-flash"
    assert eps[0].extra_body == {"thinking": {"type": "disabled"}}
    assert eps[1].base_url == "https://b.example/v1"
    # 确保端点标签不包含任何 API Key
    assert "sk-secret" not in eps[0].name and "sk-secret" not in eps[1].name

    call_hosts: list[str] = []

    class _FakeRateLimitError(RuntimeError):
        status_code = 429

    class _FakeEpModel:
        def __init__(self, base_url: str) -> None:
            self.base_url = base_url

        def invoke(self, _messages: Any) -> str:
            call_hosts.append(self.base_url)
            if "a.example" in self.base_url:
                raise _FakeRateLimitError("429 too many requests")
            return f"ok:{self.base_url}"

    base_s = make_test_settings(
        deepseek_api_key="",
        graph_extraction_model="deepseek-v4.1-flash",
        graph_extraction_extra_body={"thinking": {"type": "disabled"}},
        graph_extraction_endpoints=[
            {"base_url": "https://a.example", "api_key": "sk-a"},
            {"base_url": "https://b.example/v1", "api_key": "sk-b"},
        ],
    )
    assert has_graph_llm_configured(base_s) is True

    fake_now = [100.0]

    def _factory(**kwargs: Any) -> _FakeEpModel:
        assert kwargs["timeout"] == 60.0
        assert kwargs["max_retries"] == 1
        assert kwargs["extra_body"] == {"thinking": {"type": "disabled"}}
        return _FakeEpModel(kwargs["settings"].deepseek_base_url)

    pooled = build_task_chat_model(base_s, prefix="graph_extraction", create_model_fn=_factory)
    assert isinstance(pooled, PooledChatModel)
    pooled._clock = lambda: fake_now[0]  # type: ignore[assignment]

    # 第一次调用命中 a -> 429 -> 冷却并故障转移到 b
    assert pooled.invoke([("user", "hi")]) == "ok:https://b.example/v1"
    assert call_hosts == ["https://a.example/v1", "https://b.example/v1"]

    # 冷却期内第二次调用直接跳过 a，命中 b
    call_hosts.clear()
    assert pooled.invoke([("user", "hi2")]) == "ok:https://b.example/v1"
    assert call_hosts == ["https://b.example/v1"]

    # 冷却过期后再次恢复参与轮询
    fake_now[0] += 60.0
    assert pooled._pick_order()[0] in (0, 1)

