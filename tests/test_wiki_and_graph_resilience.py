"""Auto-Wiki 与图谱断点续传、锁泄漏、截断 JSON、双链安全与 Lint 盲区回归测试。"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from typing import Any
from unittest.mock import MagicMock

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.services.graph_rag import rebuild_kb_graph
from backend.app.services.jobs import JobCancelledError, JobProgressReporter
from backend.app.services.wiki import compute_wiki_health, create_page, ingest_kb_wiki, wiki_kb_lock
from backend.app.services.wiki.generator import (
    _infer_entity_folder_type,
    _is_noisy_wiki_entity_name,
    _parse_llm_page_output,
    _select_source_summary_chunks,
)
from backend.app.services.wiki.linkify import linkify_content, rebuild_kb_links
from backend.db.graph_models import KgEntity, KgEntityEvidence
from backend.db.knowledge_models import KnowledgeBase, KnowledgeChunk, KnowledgeSource
from backend.db.models import Tenant, User
from backend.db.wiki_models import WikiPage


def _make_kb_with_sources(
    db_session: Session, filenames: Sequence[str]
) -> tuple[KnowledgeBase, list[KnowledgeSource], list[KnowledgeChunk]]:
    tenant = Tenant(name="resilience-tenant", is_active=True)
    db_session.add(tenant)
    db_session.flush()
    user = User(username="resilience_user", hashed_password="x", tenant_id=tenant.id)
    db_session.add(user)
    db_session.flush()
    kb = KnowledgeBase(
        tenant_id=tenant.id,
        name="断点续传测试库",
        created_by=user.id,
        retrieval_config={"graph_enabled": True, "wiki_enabled": True},
    )
    db_session.add(kb)
    db_session.flush()

    sources: list[KnowledgeSource] = []
    chunks: list[KnowledgeChunk] = []
    for idx, fname in enumerate(filenames):
        src = KnowledgeSource(
            knowledge_base_id=kb.id,
            filename=fname,
            source_sha256=f"{idx:064x}",
            artifact_path=fname,
            status="ready",
            graph_status="ready",
        )
        db_session.add(src)
        db_session.flush()
        ch = KnowledgeChunk(
            source_id=src.id,
            sequence=1,
            start_offset=0,
            end_offset=60,
            content=f"{fname} 介绍 ESP32-S3 通过 SPI 接口控制 ST7789 显示屏的驱动原理。",
            chunk_role="child",
            page=1,
        )
        db_session.add(ch)
        db_session.flush()
        sources.append(src)
        chunks.append(ch)
    db_session.commit()
    return kb, sources, chunks


def test_wiki_kb_lock_mysql_uses_dedicated_autocommit_connection() -> None:
    """MySQL GET_LOCK 与 RELEASE_LOCK 必须在同一独立 AUTOCOMMIT 连接上执行，防止回滚后锁泄漏。"""
    executed_sql: list[str] = []
    ac_conn = MagicMock()

    def _exec(stmt: Any, _params: Any = None) -> MagicMock:
        sql = str(stmt)
        executed_sql.append(sql)
        res = MagicMock()
        res.scalar.return_value = 1
        return res

    ac_conn.execute.side_effect = _exec
    lock_conn = MagicMock()
    lock_conn.execution_options.return_value = ac_conn
    lock_cm = MagicMock()
    lock_cm.__enter__.return_value = lock_conn
    lock_cm.__exit__.return_value = False

    bind = MagicMock()
    bind.dialect.name = "mysql"
    bind.connect.return_value = lock_cm

    fake_session = MagicMock()
    fake_session.get_bind.return_value = bind

    with pytest.raises(RuntimeError, match="boom"):
        with wiki_kb_lock(fake_session, "kb-123"):
            raise RuntimeError("boom")

    lock_conn.execution_options.assert_called_once_with(isolation_level="AUTOCOMMIT")
    fake_session.rollback.assert_called_once()
    fake_session.execute.assert_not_called()
    assert any("GET_LOCK" in s for s in executed_sql)
    assert any("RELEASE_LOCK" in s for s in executed_sql)


def test_wiki_commit_per_page_and_resume_on_cancel(db_session: Session) -> None:
    kb, _sources, _chunks = _make_kb_with_sources(db_session, ["doc_a.md", "doc_b.md"])
    calls: list[str] = []

    class _FakeLLM:
        def generate(self, messages: Sequence[Mapping[str, str]]) -> str:
            prompt = messages[-1]["content"]
            title = prompt.split("《", 1)[1].split("》", 1)[0]
            calls.append(title)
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

    llm = _FakeLLM()
    seen_pages = [0]

    def _cancel_after_first(payload: dict[str, Any]) -> None:
        seen_pages[0] = int(payload.get("created_pages") or 0)
        if seen_pages[0] >= 1:
            raise JobCancelledError("cancelled mid-run")

    with pytest.raises(JobCancelledError):
        ingest_kb_wiki(
            db_session,
            knowledge_base_id=kb.id,
            llm=llm,
            concurrency=1,
            commit_per_page=True,
            on_progress=_cancel_after_first,
            check_cancel_fn=lambda: (_ for _ in ()).throw(JobCancelledError("stop"))
            if seen_pages[0] >= 1
            else None,
        )

    # 虽然任务中断，但第一页已持久化提交（未被整事务回滚）
    saved_after_cancel = list(
        db_session.scalars(select(WikiPage).where(WikiPage.knowledge_base_id == kb.id)).all()
    )
    assert len(saved_after_cancel) == 1

    # 使用 refresh_stale_only=True 断点续跑：跳过已提交的 doc_a，仅补齐 doc_b + kb-index
    calls.clear()
    stats = ingest_kb_wiki(
        db_session,
        knowledge_base_id=kb.id,
        llm=llm,
        refresh_stale_only=True,
        concurrency=1,
        commit_per_page=True,
    )
    assert calls == ["doc_b.md"]
    assert stats.created_pages == 2  # doc_b + kb-index 索引页


def test_graph_rebuild_resets_status_and_supports_resume(db_session: Session) -> None:
    kb, sources, chunks = _make_kb_with_sources(db_session, ["a.md", "b.md"])
    src_a, src_b = sources

    # 预置 src_a 的既有实体证据；src_b 无证据但误标 ready
    ent = KgEntity(knowledge_base_id=kb.id, name="ESP32-S3", entity_type="Concept")
    db_session.add(ent)
    db_session.flush()
    db_session.add(
        KgEntityEvidence(
            knowledge_base_id=kb.id,
            entity_id=ent.id,
            source_id=src_a.id,
            chunk_id=chunks[0].id,
        )
    )
    db_session.commit()

    def _invoke_msg(_msgs: list[dict[str, str]]) -> tuple[str, str | None]:
        return json.dumps([{"entity": "ST7789"}]), "stop"

    # resume=True：跳过已有证据且 ready 的 src_a，仅抽取 src_b
    resumed = rebuild_kb_graph(
        db_session,
        knowledge_base_id=kb.id,
        invoke_fn=lambda _: "[]",
        invoke_messages_fn=_invoke_msg,
        chunk_ratio=1.0,
        resume=True,
    )
    assert resumed["sources_skipped"] == 1
    assert resumed["sources_processed"] == 1

    # resume=False 且在首篇文档前取消：全库清空且两篇文档状态重置为 pending（不再误标 ready）
    with pytest.raises(JobCancelledError):
        rebuild_kb_graph(
            db_session,
            knowledge_base_id=kb.id,
            invoke_fn=lambda _: "[]",
            invoke_messages_fn=_invoke_msg,
            chunk_ratio=1.0,
            resume=False,
            check_cancel_fn=lambda: (_ for _ in ()).throw(JobCancelledError("cancel before doc")),
        )
    db_session.refresh(src_a)
    db_session.refresh(src_b)
    assert src_a.graph_status == "pending"
    assert src_b.graph_status == "pending"


def test_parse_llm_page_output_handles_truncated_json() -> None:
    truncated_salvageable = (
        '```json\n{"title": "cmd 命令句柄", "summary": "I2C 命令句柄摘要", '
        '"aliases": ["i2c_cmd_handle_t"], '
        '"content": "# cmd\\n\\n' + ("这是一个完整的命令句柄说明。" * 5)
    )
    title, summary, content, aliases = _parse_llm_page_output(
        truncated_salvageable,
        default_title="cmd",
        default_summary="默认摘要",
    )
    assert title == "cmd 命令句柄"
    assert summary == "I2C 命令句柄摘要"
    assert aliases == ["i2c_cmd_handle_t"]
    assert not content.lstrip().startswith("```json")

    truncated_unusable = '```json\n{"title": "cmd", "summary": "broken"'
    with pytest.raises(ValueError, match="截断"):
        _parse_llm_page_output(
            truncated_unusable,
            default_title="cmd",
            default_summary="默认摘要",
        )

    for bad_short in ("{", "ok", "短文本"):
        with pytest.raises(ValueError, match="过短"):
            _parse_llm_page_output(
                bad_short,
                default_title="spilcd",
                default_summary="默认摘要",
            )


def test_linkify_safety_word_boundary_headings_unclosed_fence_and_ambiguous_aliases() -> None:
    raw = (
        "# ESP32-S3 使用指南-LCD\n\n"
        "开发板搭载 OLED、LEDC、SPILCD、DNESP32S3 以及 iic_init 与 lcd_show_string。\n"
        "独立提及 LCD、ESP32-S3 和 正点原子 以及 冲突词。\n\n"
        "```json\n"
        "LCD ESP32-S3 正点原子\n"
    )
    linked = linkify_content(
        raw,
        self_slug="self-page",
        candidates=[
            ("lcd", "LCD", ["冲突词"]),
            ("spilcd", "SPILCD", ["冲突词"]),
            ("led", "LED", []),
            ("spi", "SPI", []),
            ("iic", "IIC", []),
            ("esp32-s3", "ESP32-S3", []),
            ("alientek-org", "广州市星翼电子科技有限公司", ["正点原子"]),
        ],
        ambiguous_terms={"冲突词"},
    )
    # 标题行与未闭合围栏代码块不得被篡改
    assert linked.startswith("# ESP32-S3 使用指南-LCD\n")
    assert linked.endswith("```json\nLCD ESP32-S3 正点原子\n")
    # 词内不得被截断
    for bad in ("O[[led]]", "[[led]]C", "[[spi]]L", "[[iic]]_", "[[lcd]]_", "N[[esp32-s3]]"):
        assert bad not in linked
    # 独立词保留展示名，歧义词不被插链，零嵌套
    assert "[[lcd|LCD]]" in linked
    assert "[[esp32-s3|ESP32-S3]]" in linked
    assert "[[alientek-org|正点原子]]" in linked
    assert "冲突词" in linked
    assert "[[lcd|冲突词]]" not in linked and "[[spilcd|冲突词]]" not in linked
    assert "[[[" not in linked


def test_lint_detects_corrupted_links_raw_json_and_true_orphans(db_session: Session) -> None:
    kb, _sources, _chunks = _make_kb_with_sources(db_session, ["x.md"])
    create_page(
        db_session,
        knowledge_base_id=kb.id,
        slug="kb-index",
        title="总览",
        page_type="index",
        content="- [[orphan-page]]\n- [[bad-json]]",
        edit_source="pipeline",
        status="published",
    )
    create_page(
        db_session,
        knowledge_base_id=kb.id,
        slug="orphan-page",
        title="孤儿页",
        content="正文没有任何其他页面引用，且含 [[[[nested]]-broken]]。",
        edit_source="pipeline",
        status="published",
    )
    create_page(
        db_session,
        knowledge_base_id=kb.id,
        slug="bad-json",
        title="cmd",
        summary="```json",
        content='```json\n{"title": "cmd"',
        edit_source="pipeline",
        status="published",
    )
    linked_count = rebuild_kb_links(db_session, knowledge_base_id=kb.id, apply_linkify=False)
    assert linked_count == 3  # 每页最多计 1 次，不重复计数

    health = compute_wiki_health(db_session, knowledge_base_id=kb.id)
    assert "orphan-page" in health["orphan_pages"]
    assert "bad-json" in health["raw_json_pages"]
    assert any(item["slug"] == "orphan-page" for item in health["corrupted_links"])


def test_wiki_summary_sampling_noise_filter_taxonomy_and_timer_reset() -> None:
    # 1. 噪音过滤与规则分类
    assert _is_noisy_wiki_entity_name("t") is True
    assert _is_noisy_wiki_entity_name("cmd") is True
    assert _is_noisy_wiki_entity_name("123") is True
    assert _is_noisy_wiki_entity_name("ESP32-S3") is False
    assert _infer_entity_folder_type("SPI", "Concept") == "Protocol"
    assert _infer_entity_folder_type("CMakeLists.txt", "Concept") == "Resource"
    assert _infer_entity_folder_type("lcd_show_string", "Concept") == "Operation"
    assert _infer_entity_folder_type("广州市星翼电子科技有限公司", "Concept") == "Organization"
    assert _infer_entity_folder_type("温湿度传感器模块", "Concept") == "Product"
    assert _infer_entity_folder_type("ESP32-S3", "Concept") == "Concept"
    assert _infer_entity_folder_type("MyArch", "Architecture") == "Architecture"

    # 2. 文档概览均匀抽样跳过样板页
    fake_chunks = [
        KnowledgeChunk(
            source_id="s1",
            sequence=0,
            start_offset=0,
            end_offset=50,
            content="版权所有 修订历史 V1.0 第一次发布 www.openedv.com",
            chunk_role="child",
            page=1,
        )
    ] + [
        KnowledgeChunk(
            source_id="s1",
            sequence=i,
            start_offset=i * 50,
            end_offset=(i + 1) * 50,
            content=f"第 {i} 章技术正文内容介绍外设驱动与寄存器配置。",
            chunk_role="child",
            page=i + 1,
        )
        for i in range(1, 21)
    ]
    picked = _select_source_summary_chunks(fake_chunks, limit=6)
    assert len(picked) == 6
    assert picked[0].sequence == 1  # 跳过封面修订页
    assert picked[-1].sequence == 20  # 覆盖到文末

    # 3. 验证 JobProgressReporter.reset_timer()
    now = [10.0]
    reporter = JobProgressReporter("job-1", clock=lambda: now[0])
    now[0] = 150.0  # 模拟等锁 140s
    assert reporter._elapsed_sec() == 140.0
    reporter.reset_timer()
    now[0] = 155.0
    assert reporter._elapsed_sec() == 5.0


def test_wiki_cancel_polling_exits_quickly_even_with_slow_future(db_session: Session) -> None:
    kb, _sources, _chunks = _make_kb_with_sources(db_session, ["slow1.md", "slow2.md"])
    release = threading.Event()

    class _BlockingLLM:
        def generate(self, messages: Sequence[Mapping[str, str]]) -> str:
            _ = messages
            release.wait(timeout=5.0)
            return json.dumps({"title": "x", "summary": "x", "content": "y" * 60})

        def stream(self, messages: Sequence[Mapping[str, str]]) -> Iterator[str]:
            yield self.generate(messages)

    started = time.monotonic()
    cancel_calls = [0]

    def _cancel_immediately() -> None:
        cancel_calls[0] += 1
        if cancel_calls[0] >= 3:
            raise JobCancelledError("fast cancel")

    try:
        with pytest.raises(JobCancelledError):
            ingest_kb_wiki(
                db_session,
                knowledge_base_id=kb.id,
                llm=_BlockingLLM(),
                concurrency=2,
                check_cancel_fn=_cancel_immediately,
            )
    finally:
        release.set()
    elapsed = time.monotonic() - started
    assert elapsed < 2.0


def test_source_graph_chunk_level_checkpoint_resume_and_cleanup(
    db_session: Session, tmp_path: Any
) -> None:
    """单文档分块级检查点：中途取消保留已提交单元与拒答单元，resume=True 仅补跑剩余单元。"""
    from backend.app.services.graph_rag import extract_source_graph
    from backend.app.services.graph_rag.extractor import (
        ModelDeclinedError,
        _graph_checkpoint_path,
    )

    kb, sources, _chunks = _make_kb_with_sources(db_session, ["long_doc.md"])
    src = sources[0]
    for seq in range(2, 6):
        db_session.add(
            KnowledgeChunk(
                source_id=src.id,
                sequence=seq,
                start_offset=seq * 40,
                end_offset=(seq + 1) * 40,
                content=(
                    f"第 {seq} 章详细介绍模块 MOD{seq} 与高精度传感器 SEN{seq} "
                    "之间的 SPI 通信协议、时序要求和寄存器初始化步骤。"
                ),
                chunk_role="child",
                page=seq,
            )
        )
    db_session.commit()

    cp_dir = tmp_path / "_graph_checkpoints"
    called_texts: list[str] = []

    def _invoke_with_decline(msgs: list[dict[str, str]]) -> tuple[str, str | None]:
        txt = msgs[-1]["content"]
        called_texts.append(txt)
        if "MOD2" in txt:
            raise ModelDeclinedError("no entities")
        return json.dumps([{"entity": f"ENT_{len(called_texts)}"}]), "stop"

    cancel_at = [0]

    def _on_prog(done: int, *_args: Any) -> None:
        cancel_at[0] = done

    # 在第 3 个单元处理完后触发取消（覆盖 2 个成功 + 1 个拒答）
    with pytest.raises(JobCancelledError):
        extract_source_graph(
            db_session,
            knowledge_base_id=kb.id,
            source_id=src.id,
            invoke_fn=lambda _: "[]",
            invoke_messages_fn=_invoke_with_decline,
            chunk_ratio=1.0,
            extraction_unit="child",
            concurrency=1,
            on_progress=_on_prog,
            check_cancel_fn=lambda: (_ for _ in ()).throw(JobCancelledError("mid cancel"))
            if cancel_at[0] >= 3
            else None,
            resume=True,
            checkpoint_dir=cp_dir,
            checkpoint_interval=2,
        )

    cp_path = _graph_checkpoint_path(cp_dir, kb.id, src.id)
    assert cp_path.is_file()
    assert len(called_texts) == 3

    # 续跑：只调用剩余 2 个单元（跳过已完成的 2 个与拒答的 1 个）
    called_texts.clear()
    res = extract_source_graph(
        db_session,
        knowledge_base_id=kb.id,
        source_id=src.id,
        invoke_fn=lambda _: "[]",
        invoke_messages_fn=_invoke_with_decline,
        chunk_ratio=1.0,
        extraction_unit="child",
        concurrency=1,
        resume=True,
        checkpoint_dir=cp_dir,
        checkpoint_interval=2,
    )
    assert len(called_texts) == 2
    assert res["chunks_processed"] == 4
    assert res["chunks_declined"] == 1
    assert res["chunks_failed"] == 0
    # 全部成功后检查点文件自动清理
    assert not cp_path.exists()


def test_celery_visibility_timeout_terminal_guard_json_strict_and_pool_backoff(
    db_session: Session,
) -> None:
    """验证 4 项全量构建稳定性修复：visibility_timeout、终态幂等、strict=False 与指数退避。"""
    from backend.app.core.celery_app import celery_app
    from backend.app.services.graph_rag.extractor import _load_json_array
    from backend.app.services.jobs import create_kb_job, is_kb_job_terminal
    from backend.app.services.llm_pool import LLMEndpoint, PooledChatModel
    from tests.conftest import make_test_settings

    # 1. Redis visibility_timeout >= 8 小时，防止超 1 小时任务重投清库
    opts = celery_app.conf.broker_transport_options or {}
    assert int(opts.get("visibility_timeout", 0)) >= 28800

    # 2. KbJob 终态幂等守卫
    kb, _sources, _chunks = _make_kb_with_sources(db_session, ["idem.md"])
    job = create_kb_job(db_session, knowledge_base_id=kb.id, job_type="graph_rebuild")
    db_session.commit()
    assert is_kb_job_terminal(db_session, job.id) is False
    job.status = "partial_failed"
    db_session.commit()
    assert is_kb_job_terminal(db_session, job.id) is True

    # 3. _load_json_array 容忍未转义控制字符（strict=False）
    raw_with_ctrl = '[{"entity": "ESP32-S3", "entity_attributes": ["第1行\n第2行"]}]'
    parsed = _load_json_array(raw_with_ctrl)
    assert isinstance(parsed, list) and parsed[0]["entity"] == "ESP32-S3"

    # 4. PooledChatModel 指数退避冷却：20 -> 40 -> 80，成功后归零
    now = [0.0]

    class _TimeoutErr(RuntimeError):
        pass

    class _EpModel:
        def __init__(self, url: str, fail_a: list[bool]) -> None:
            self.url = url
            self.fail_a = fail_a

        def invoke(self, _msgs: Any) -> str:
            if "bad.example" in self.url and self.fail_a[0]:
                raise _TimeoutErr("Request timed out.")
            return f"ok:{self.url}"

    fail_a = [True]
    eps = [
        LLMEndpoint("ep-1(bad.example)", "https://bad.example/v1", "k1", "m"),
        LLMEndpoint("ep-2(good.example)", "https://good.example/v1", "k2", "m"),
    ]
    pooled = PooledChatModel(
        eps,
        base_settings=make_test_settings(),
        create_model_fn=lambda **kw: _EpModel(kw["settings"].deepseek_base_url, fail_a),
        cooldown_sec=20.0,
        clock=lambda: now[0],
    )
    pooled.invoke([("user", "1")])
    assert pooled._cooldown_until[0] == 20.0
    now[0] = 25.0
    pooled._rr_cursor = 0
    pooled.invoke([("user", "2")])
    assert pooled._cooldown_until[0] == 65.0  # 25 + 40
    fail_a[0] = False
    now[0] = 70.0
    pooled._rr_cursor = 0
    pooled.invoke([("user", "3")])
    assert pooled._consecutive_failures[0] == 0
    assert pooled._cooldown_until[0] == 0.0


