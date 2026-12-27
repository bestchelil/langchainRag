"""统一知识库异步任务进度追踪、回调、接口与对账测试。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from backend.app.services.graph_rag import extract_source_graph, rebuild_kb_graph
from backend.app.services.jobs import (
    JobCancelledError,
    JobProgressReporter,
    compute_eta_sec,
    create_kb_job,
    find_active_kb_job,
    request_cancel_kb_job,
)
from backend.app.services.knowledge_embedding import OpenAICompatibleEmbeddings
from backend.app.services.knowledge_vector import index_source_chunks
from backend.app.services.reconcile import reconcile_stale_sources
from backend.app.services.wiki import ingest_kb_wiki
from backend.db.job_models import KbJob
from backend.db.knowledge_models import (
    KbRole,
    KnowledgeBase,
    KnowledgeBaseMember,
    KnowledgeChunk,
    KnowledgeSource,
)


def _seed_kb_with_source(
    session: Session,
    *,
    owner_id: str,
    chunk_count: int = 3,
    filename: str = "demo.pdf",
) -> tuple[KnowledgeBase, KnowledgeSource]:
    kb = KnowledgeBase(name="Progress KB", created_by=owner_id)
    session.add(kb)
    session.flush()
    session.add(KnowledgeBaseMember(knowledge_base_id=kb.id, user_id=owner_id, role=KbRole.owner))
    src = KnowledgeSource(
        knowledge_base_id=kb.id,
        filename=filename,
        source_sha256="a" * 64,
        artifact_path="/tmp/demo.pdf",
        status="ready",
        parent_count=1,
        child_count=chunk_count,
    )
    session.add(src)
    session.flush()
    for i in range(chunk_count):
        session.add(
            KnowledgeChunk(
                source_id=src.id,
                sequence=i,
                start_offset=i * 100,
                end_offset=(i + 1) * 100,
                content=f"ESP32-S3 GPIO{i} supports SPI and UART communication protocols." * 3,
                chunk_role="child",
            )
        )
    session.commit()
    return kb, src


def test_compute_eta_sec() -> None:
    assert compute_eta_sec(10.0, 2, 10) == 40
    assert compute_eta_sec(10.0, 0, 10) is None
    assert compute_eta_sec(10.0, 10, 10) is None
    assert compute_eta_sec(0.0, 2, 10) is None


def test_reporter_throttling_and_cancel(db_session: Session, user_factory) -> None:
    owner, _ = user_factory("job_owner")
    kb, _ = _seed_kb_with_source(db_session, owner_id=owner.id, chunk_count=2)
    job = create_kb_job(
        db_session,
        knowledge_base_id=kb.id,
        job_type="graph_rebuild",
        message="init",
    )
    db_session.commit()

    now_val = [100.0]

    def fake_clock() -> float:
        return now_val[0]

    sf = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)
    reporter = JobProgressReporter(
        job.id, session_factory=sf, min_interval_sec=1.0, clock=fake_clock
    )
    reporter.start(stage="graph_extract", total=10, message="start")

    # 仅过 0.2s，同一阶段应被节流跳过
    now_val[0] = 100.2
    reporter.update(stage="graph_extract", current=1, total=10, message="skip")
    db_session.expire_all()
    refreshed = db_session.get(KbJob, job.id)
    assert refreshed is not None
    assert refreshed.current == 0
    assert refreshed.status == "running"

    # 超过 1s，正常写入并计算 ETA
    now_val[0] = 102.0
    reporter.update(stage="graph_extract", current=2, total=10, message="step 2")
    db_session.expire_all()
    refreshed = db_session.get(KbJob, job.id)
    assert refreshed is not None
    assert refreshed.current == 2
    assert refreshed.percent == 20
    assert refreshed.metrics is not None
    assert refreshed.metrics["eta_sec"] == 8

    # 标记取消后下一次更新抛出 JobCancelledError
    request_cancel_kb_job(db_session, knowledge_base_id=kb.id, job_id=job.id)
    db_session.commit()
    now_val[0] = 104.0
    with pytest.raises(JobCancelledError):
        reporter.update(stage="graph_extract", current=3, total=10, message="should cancel")

    reporter.cancel(message="done cancel")
    db_session.expire_all()
    refreshed = db_session.get(KbJob, job.id)
    assert refreshed is not None
    assert refreshed.status == "cancelled"
    assert refreshed.stage == "cancelled"


def test_embedding_and_vector_progress_callbacks(db_session: Session, user_factory) -> None:
    owner, _ = user_factory("vec_owner")
    kb, src = _seed_kb_with_source(db_session, owner_id=owner.id, chunk_count=5)

    emb = OpenAICompatibleEmbeddings(
        base_url="http://fake",
        api_key="k",
        model="m",
        batch_size=2,
    )
    emb._embed = lambda inputs: [[0.1, 0.2] for _ in inputs]  # type: ignore[method-assign]

    class FakeBackend:
        def __init__(self) -> None:
            self.records: list[dict] = []

        def upsert(self, *, records: list[dict]) -> None:
            self.records.extend(records)

    events: list[tuple[str, int, int]] = []
    backend = FakeBackend()
    count = index_source_chunks(
        db_session,
        knowledge_base_id=kb.id,
        source_id=src.id,
        embeddings=emb,
        backend=backend,  # type: ignore[arg-type]
        dimension=2,
        embedding_model_id="m",
        on_progress=lambda stage, done, total: events.append((stage, done, total)),
    )
    assert count == 5
    assert ("embedding", 2, 5) in events
    assert ("embedding", 4, 5) in events
    assert ("embedding", 5, 5) in events
    assert ("upserting", 5, 5) in events


def test_graph_extract_and_rebuild_progress(db_session: Session, user_factory) -> None:
    owner, _ = user_factory("graph_owner")
    kb, src = _seed_kb_with_source(db_session, owner_id=owner.id, chunk_count=3)

    def fake_invoke(prompt: str) -> str:
        if "Extract all entities" in prompt:
            return '[{"title":"ESP32-S3","type":"Product","description":"MCU"}]'
        return "[]"

    src_events: list[tuple[int, int, int, int, int]] = []
    extract_source_graph(
        db_session,
        knowledge_base_id=kb.id,
        source_id=src.id,
        invoke_fn=fake_invoke,
        chunk_ratio=1.0,
        extraction_mode="two_stage",
        on_progress=lambda done, total, failed, ents, rels: src_events.append(
            (done, total, failed, ents, rels)
        ),
    )
    assert src_events[0][0] == 0
    assert src_events[-1][0] == 3
    assert src_events[-1][1] == 3

    kb_events: list[dict[str, object]] = []
    stats = rebuild_kb_graph(
        db_session,
        knowledge_base_id=kb.id,
        invoke_fn=fake_invoke,
        chunk_ratio=1.0,
        extraction_mode="two_stage",
        on_progress=lambda payload: kb_events.append(dict(payload)),
    )
    assert stats["sources_processed"] == 1
    assert kb_events[0]["current"] == 0
    assert kb_events[0]["total"] == 3
    assert kb_events[-1]["current"] == 3
    assert kb_events[-1]["doc_index"] == 1
    assert kb_events[-1]["doc_total"] == 1

    # 取消异常应向上透传而不是被吞掉
    def cancel_cb(done: int, total: int, failed: int, ents: int, rels: int) -> None:
        if done >= 1:
            raise JobCancelledError("stop")

    with pytest.raises(JobCancelledError):
        extract_source_graph(
            db_session,
            knowledge_base_id=kb.id,
            source_id=src.id,
            invoke_fn=fake_invoke,
            chunk_ratio=1.0,
            extraction_mode="two_stage",
            on_progress=cancel_cb,
        )


def test_wiki_ingest_progress_and_cancel(db_session: Session, user_factory) -> None:
    owner, _ = user_factory("wiki_owner")
    kb, _ = _seed_kb_with_source(db_session, owner_id=owner.id, chunk_count=2)

    wiki_events: list[dict] = []
    ingest_kb_wiki(
        db_session,
        knowledge_base_id=kb.id,
        llm=None,
        on_progress=lambda p: wiki_events.append(dict(p)),
    )
    stages = [e["stage"] for e in wiki_events]
    assert "wiki_source" in stages
    assert "wiki_linkify" in stages

    def cancel_on_source(payload: dict) -> None:
        raise JobCancelledError("cancel wiki")

    with pytest.raises(JobCancelledError):
        ingest_kb_wiki(
            db_session,
            knowledge_base_id=kb.id,
            llm=None,
            on_progress=cancel_on_source,
        )


def test_jobs_api_and_reconcile(client, db_session: Session, user_factory, monkeypatch) -> None:
    owner, owner_headers = user_factory("api_job_owner")
    outsider, outsider_headers = user_factory("api_job_outsider")
    kb, _ = _seed_kb_with_source(db_session, owner_id=owner.id, chunk_count=2)

    # 非成员应被拒绝
    denied = client.get(f"/api/knowledge-bases/{kb.id}/jobs", headers=outsider_headers)
    assert denied.status_code == 403

    # 创建并查询任务 + 取消 queued 任务
    job = create_kb_job(
        db_session,
        knowledge_base_id=kb.id,
        job_type="graph_rebuild",
        message="queued test",
    )
    db_session.commit()

    # 测试图谱重建幂等复用
    class DummyTask:
        id = "celery-should-not-run"

    monkeypatch.setattr(
        "backend.app.api.graph.rebuild_kb_graph_task.delay",
        lambda *a, **k: DummyTask(),
    )
    dup = client.post(
        f"/api/knowledge-bases/{kb.id}/graph/rebuild?async_process=true",
        json={"confirm_model_costs": True},
        headers=owner_headers,
    )
    assert dup.status_code == 200
    assert dup.json()["already_running"] is True
    assert dup.json()["job_id"] == job.id

    listed = client.get(
        f"/api/knowledge-bases/{kb.id}/jobs?active_only=true",
        headers=owner_headers,
    )
    assert listed.status_code == 200
    assert len(listed.json()["items"]) == 1
    assert listed.json()["items"][0]["id"] == job.id

    cancelled = client.post(
        f"/api/knowledge-bases/{kb.id}/jobs/{job.id}/cancel",
        headers=owner_headers,
    )
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    assert find_active_kb_job(db_session, knowledge_base_id=kb.id, job_type="graph_rebuild") is None

    # 验证 reconcile 清理僵尸任务
    stuck = create_kb_job(
        db_session,
        knowledge_base_id=kb.id,
        job_type="wiki_ingest",
        message="stuck job",
    )
    stuck.status = "running"
    stuck.updated_at = datetime.now(UTC) - timedelta(hours=3)
    db_session.commit()

    res = reconcile_stale_sources(
        db_session,
        kb_id=kb.id,
        stale_minutes=60,
        repair=True,
    )
    assert stuck.id in res["stuck_kb_job_ids"]
    assert res["marked_kb_jobs_count"] == 1
    db_session.expire_all()
    fixed = db_session.scalar(select(KbJob).where(KbJob.id == stuck.id))
    assert fixed is not None
    assert fixed.status == "failed"
    assert fixed.stage == "failed"
    assert outsider.id != owner.id
