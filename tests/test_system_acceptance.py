"""System acceptance tests: RBAC matrix, large-doc budget, observability, and extension slots."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models import BaseChatModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.api.chat import get_tool_calling_llm
from backend.app.core import health as health_mod
from backend.app.core.observability import LLM_CALLS_TOTAL
from backend.app.core.ports import ToolCallingLLMProvider
from backend.app.services.graph_rag import MySQLGraphStore
from backend.app.services.ingestion.pipeline import ingest_kb_document
from backend.app.services.qa.llm_adapter import (
    CallableToolCallingLLMProvider,
    LangChainLLMProvider,
)
from backend.app.services.retrieval import HybridGraphRetriever, RetrievalOptions
from backend.db.chat_models import ChatMessage
from backend.db.knowledge_models import KbRole, KnowledgeBase, KnowledgeChunk, KnowledgeSource
from backend.db.models import Role
from tests.conftest import make_test_settings
from tests.test_kb_ingestion_pipeline import FakeEmbeddings, FakeVectorStore


def test_multi_tenant_and_kb_rbac_matrix(
    client: TestClient,
    user_factory,
    tenant_factory,
) -> None:
    t1 = tenant_factory("accept-tenant-1")
    t2 = tenant_factory("accept-tenant-2")

    _, owner_headers = user_factory("acc_owner", role=Role.uploader, tenant_id=t1.id)
    editor_user, editor_headers = user_factory("acc_editor", role=Role.uploader, tenant_id=t1.id)
    viewer_user, viewer_headers = user_factory("acc_viewer", role=Role.viewer, tenant_id=t1.id)
    _, outsider_headers = user_factory("acc_outsider", role=Role.uploader, tenant_id=t1.id)
    _, cross_tenant_headers = user_factory("acc_cross", role=Role.admin, tenant_id=t2.id)

    create_resp = client.post(
        "/api/knowledge-bases",
        json={"name": "验收隔离库", "description": "RBAC matrix"},
        headers=owner_headers,
    )
    assert create_resp.status_code == 201
    kb_id = create_resp.json()["id"]

    # 添加 editor 与 viewer 成员
    assert (
        client.post(
            f"/api/knowledge-bases/{kb_id}/members",
            json={"user_id": editor_user.id, "role": KbRole.editor.value},
            headers=owner_headers,
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/api/knowledge-bases/{kb_id}/members",
            json={"user_id": viewer_user.id, "role": KbRole.viewer.value},
            headers=owner_headers,
        ).status_code
        == 201
    )

    # 跨租户管理员 & 同租户非成员均被 403 拦截
    for denied_headers in (outsider_headers, cross_tenant_headers):
        assert (
            client.get(f"/api/knowledge-bases/{kb_id}", headers=denied_headers).status_code == 403
        )
        assert (
            client.patch(
                f"/api/knowledge-bases/{kb_id}",
                json={"name": "越权篡改"},
                headers=denied_headers,
            ).status_code
            == 403
        )
        assert (
            client.get(
                f"/api/knowledge-bases/{kb_id}/search-literal",
                params={"q": "test"},
                headers=denied_headers,
            ).status_code
            == 403
        )
        assert (
            client.get(f"/api/knowledge-bases/{kb_id}/graph", headers=denied_headers).status_code
            == 403
        )
        assert (
            client.post(
                "/api/chat/sessions",
                json={"title": "越权会话", "knowledge_base_ids": [kb_id], "agent_mode": "rag"},
                headers=denied_headers,
            ).status_code
            == 403
        )

    # viewer 可读不可写
    assert client.get(f"/api/knowledge-bases/{kb_id}", headers=viewer_headers).status_code == 200
    assert (
        client.get(f"/api/knowledge-bases/{kb_id}/graph", headers=viewer_headers).status_code == 200
    )
    assert (
        client.patch(
            f"/api/knowledge-bases/{kb_id}",
            json={"name": "只读篡改"},
            headers=viewer_headers,
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/knowledge-bases/{kb_id}/sources/upload",
            files={"file": ("v.txt", b"viewer cannot upload", "text/plain")},
            headers=viewer_headers,
        ).status_code
        == 403
    )

    # editor 可更新描述，不可删除 KB 或管理成员
    assert (
        client.patch(
            f"/api/knowledge-bases/{kb_id}",
            json={"description": "editor updated"},
            headers=editor_headers,
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/knowledge-bases/{kb_id}/members",
            json={"user_id": editor_user.id, "role": KbRole.owner.value},
            headers=editor_headers,
        ).status_code
        == 403
    )
    assert client.delete(f"/api/knowledge-bases/{kb_id}", headers=editor_headers).status_code == 403


def test_large_document_chunking_and_dual_track_budget_cap(
    db_session: Session,
    tmp_path: Path,
) -> None:
    sections = []
    for idx in range(1, 35):
        sections.append(
            f"# 第{idx}章 系统治理与双轨检索规范\n\n"
            f"章节 {idx} 详细说明了 FastAPI 与 Milvus 在第 {idx} 阶段的隔离校验与父子分块策略。"
            + (" 核心验收指标要求预算上限严格可控且零孤立残留。" * 8)
            + f"\n\n```python\ndef check_stage_{idx}():\n    return {idx}\n```\n\n"
            f"| 编号 | 模块 | 状态 |\n| --- | --- | --- |\n| {idx} | GraphRAG | ready |\n"
        )
    big_md = "\n".join(sections).encode("utf-8")
    assert len(big_md) > 15000

    kb = KnowledgeBase(
        name="大文档压测库",
        created_by="u1",
        chunk_config={
            "parent_chunk_size": 1200,
            "parent_chunk_overlap": 0,
            "child_chunk_size": 250,
            "child_chunk_overlap": 50,
        },
        retrieval_config={"graph_enabled": True, "graph_hops": 2},
    )
    db_session.add(kb)
    db_session.flush()

    settings = make_test_settings(
        kb_asset_dir=tmp_path / "assets",
        docreader_engine="local",
        embedding_dim=4,
        embedding_model="fake-embed",
    )
    ingest_res = ingest_kb_document(
        db_session,
        knowledge_base_id=kb.id,
        filename="large_spec.md",
        content=big_md,
        settings=settings,
        asset_root=tmp_path / "assets",
        kb=kb,
    )
    assert ingest_res.parent_count >= 10
    assert ingest_res.child_count >= ingest_res.parent_count

    src = db_session.get(KnowledgeSource, ingest_res.source_id)
    assert src is not None
    src.status = "ready"
    db_session.flush()

    # 校验子块字符偏移完全落在父块边界内
    chunks = list(
        db_session.scalars(
            select(KnowledgeChunk)
            .where(KnowledgeChunk.source_id == src.id)
            .order_by(KnowledgeChunk.sequence)
        ).all()
    )
    parents_by_id = {c.id: c for c in chunks if c.chunk_role == "parent"}
    children = [c for c in chunks if c.chunk_role == "child"]
    for child in children:
        if child.parent_id:
            parent = parents_by_id[child.parent_id]
            assert parent.start_offset <= child.start_offset
            assert child.end_offset <= parent.end_offset

    # 索引部分子块与图谱三元组并验证双轨预算上限
    embeddings = FakeEmbeddings(dim=4)
    store = FakeVectorStore()
    from backend.app.services.knowledge_vector import index_source_chunks

    index_source_chunks(
        db_session,
        knowledge_base_id=kb.id,
        source_id=src.id,
        embeddings=embeddings,
        backend=store,
        dimension=4,
        embedding_model_id="fake-embed",
        auto_create_collection=True,
    )
    gstore = MySQLGraphStore(db_session)
    gstore.save_chunk_graph(
        knowledge_base_id=kb.id,
        source_id=src.id,
        chunk_id=children[0].id,
        entities=[
            {"title": "FastAPI", "type": "Product", "description": "API 网关"},
            {"title": "Milvus", "type": "Product", "description": "向量引擎"},
            {"title": "GraphRAG", "type": "Concept", "description": "图谱检索"},
        ],
        relations=[
            {"source": "FastAPI", "target": "Milvus", "description": "查询", "strength": 9},
            {"source": "GraphRAG", "target": "Milvus", "description": "协同", "strength": 8},
        ],
    )
    db_session.commit()

    retriever = HybridGraphRetriever(
        session=db_session,
        embeddings=embeddings,
        vector_store=store,
        graph_store=gstore,
        settings=settings,
    )
    bundle = retriever.retrieve(
        query="FastAPI 和 Milvus 的隔离校验规范",
        knowledge_base_ids=[kb.id],
        options=RetrievalOptions(top_k=8, budget_chars=1200, graph_budget_ratio=0.22),
    )
    alloc = bundle.retrieval_meta["budget_allocation"]
    assert alloc["graph_used_chars"] <= alloc["graph_quota_chars"]
    assert alloc["graph_quota_chars"] <= int(round(1200 * 0.25)) + 1
    assert alloc["total_used_chars"] <= 1200
    assert bundle.context_chars <= 1200


def test_observability_llm_metrics_and_health_probes(
    client: TestClient,
    user_factory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _FakeChatModel:
        model_name = "test-llm-v5"

        def __init__(self, *, should_fail: bool = False) -> None:
            self.should_fail = should_fail

        def invoke(self, _msgs):
            if self.should_fail:
                raise RuntimeError("boom")
            return SimpleNamespace(content="ok-answer")

        def stream(self, _msgs):
            if self.should_fail:
                raise RuntimeError("stream-boom")
            yield SimpleNamespace(content="part1")
            yield SimpleNamespace(content="part2")

    before_ok = LLM_CALLS_TOTAL.labels(model="test-llm-v5", status="ok")._value.get()
    before_err = LLM_CALLS_TOTAL.labels(model="test-llm-v5", status="error")._value.get()

    provider = LangChainLLMProvider(cast(BaseChatModel, _FakeChatModel()))
    assert provider.generate([{"role": "user", "content": "hi"}]) == "ok-answer"
    assert "".join(provider.stream([{"role": "user", "content": "hi"}])) == "part1part2"

    err_provider = LangChainLLMProvider(cast(BaseChatModel, _FakeChatModel(should_fail=True)))
    with pytest.raises(RuntimeError, match="boom"):
        err_provider.generate([{"role": "user", "content": "hi"}])
    with pytest.raises(RuntimeError, match="stream-boom"):
        list(err_provider.stream([{"role": "user", "content": "hi"}]))

    assert LLM_CALLS_TOTAL.labels(model="test-llm-v5", status="ok")._value.get() == before_ok + 2
    assert (
        LLM_CALLS_TOTAL.labels(model="test-llm-v5", status="error")._value.get() == before_err + 2
    )

    # /health/dependencies 需鉴权
    assert client.get("/health/dependencies").status_code == 401
    _, headers = user_factory("ops_user", role=Role.admin)

    class _FakeRedis:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            return None

        def ping(self) -> bool:
            return True

    class _FakeCelery:
        def __init__(self, *args, **kwargs) -> None:
            self.conf = SimpleNamespace(broker_connection_timeout=1)
            ping_obj = SimpleNamespace(ping=lambda: {"w1": {"ok": "pong"}})
            self.control = SimpleNamespace(inspect=lambda timeout=1: ping_obj)

        def close(self) -> None:
            return None

    monkeypatch.setattr("redis.Redis.from_url", lambda *a, **kw: _FakeRedis())
    monkeypatch.setattr("celery.Celery", _FakeCelery)

    class _FakeMilvusHealth:
        def __init__(self, **_kwargs) -> None:
            pass

        def list_collections(self) -> list[str]:
            return ["kb_isolated_chunks"]

    monkeypatch.setattr("pymilvus.MilvusClient", _FakeMilvusHealth)

    deps = client.get("/health/dependencies", headers=headers)
    assert deps.status_code == 200
    assert deps.json()["checks"]["database"] == "up"
    assert deps.json()["checks"]["broker"] == "up"
    assert deps.json()["checks"]["vector_store"] == "up"
    assert deps.json()["checks"]["worker"] == "up"

    # /metrics 暴露 HTTP 与 LLM 指标
    metrics_resp = client.get("/metrics")
    assert metrics_resp.status_code == 200
    assert "http_requests_total" in metrics_resp.text
    assert "llm_calls_total" in metrics_resp.text
    assert "llm_call_duration_seconds" in metrics_resp.text

    # 模拟数据库探针异常 -> 503
    def _broken_engine():
        raise RuntimeError("db down")

    monkeypatch.setattr(health_mod, "get_engine", _broken_engine)
    unready = client.get("/health/ready")
    assert unready.status_code == 503
    assert unready.json()["database"] == "down"


def test_react_mode_extension_boundary_contract(
    client: TestClient,
    db_session: Session,
    user_factory,
) -> None:
    assert hasattr(ToolCallingLLMProvider, "invoke_with_tools")
    _, headers = user_factory("react_user", role=Role.uploader)
    kb_resp = client.post("/api/knowledge-bases", json={"name": "扩展边界库"}, headers=headers)
    kb_id = kb_resp.json()["id"]
    sess_resp = client.post(
        "/api/chat/sessions",
        json={"title": "ReAct 边界测试", "knowledge_base_ids": [kb_id], "agent_mode": "react"},
        headers=headers,
    )
    assert sess_resp.status_code == 201
    sess_id = sess_resp.json()["id"]

    # 模型调用失败时返回受控 GENERATION_FAILED 降级事件并持久化助手提示，不泄露堆栈
    def _broken_react(_messages, _tools):
        raise RuntimeError("upstream secret key leaked?")

    client.app.dependency_overrides[get_tool_calling_llm] = lambda: CallableToolCallingLLMProvider(  # type: ignore[attr-defined]
        _broken_react
    )
    sse = client.post(
        f"/api/chat/sessions/{sess_id}/messages",
        json={"content": "请调用工具查询"},
        headers=headers,
    )
    assert sse.status_code == 200
    assert "GENERATION_FAILED" in sse.text
    assert "upstream secret key" not in sse.text

    msgs = list(
        db_session.scalars(
            select(ChatMessage)
            .where(ChatMessage.session_id == sess_id)
            .order_by(ChatMessage.created_at.asc())
        ).all()
    )
    assert len(msgs) == 2
    assert msgs[1].role == "assistant"
    assert msgs[1].tool_calls == []
    assert msgs[1].citations == []
