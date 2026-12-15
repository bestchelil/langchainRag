"""Phase 3 Step 4 测试：/api/chat 流式 RAG 问答、澄清门控与 /search 混合检索接口。"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from backend.app.api import knowledge_bases as kb_api
from backend.app.api.chat import get_chat_model_fn, get_qa_service, get_tool_calling_llm
from backend.app.core.ports import ToolAwareResponse, ToolCallRequest
from backend.app.services.qa import CallableToolCallingLLMProvider, KnowledgeQAService
from backend.app.services.retrieval import KnowledgeRetriever
from backend.db.knowledge_models import KnowledgeBase, KnowledgeChunk, KnowledgeSource
from backend.db.models import Role
from tests.conftest import make_test_settings
from tests.test_hybrid_retriever import _FakeEmbeddings, _FakeHybridStore


def _parse_sse(raw: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    for block in raw.strip().split("\n\n"):
        if not block.strip():
            continue
        ev_name = ""
        ev_data = ""
        for line in block.splitlines():
            if line.startswith("event: "):
                ev_name = line[7:].strip()
            elif line.startswith("data: "):
                ev_data = line[6:].strip()
        if ev_name and ev_data:
            events.append((ev_name, json.loads(ev_data)))
    return events


class _StreamingFakeLLM:
    def __init__(self, chunks: list[str], clarify_json: str = "") -> None:
        self.chunks = chunks
        self.clarify_json = clarify_json
        self.calls: list[list[dict[str, str]]] = []

    def generate(self, messages) -> str:
        self.calls.append([dict(m) for m in messages])
        return self.clarify_json or "".join(self.chunks)

    def stream(self, messages):
        self.calls.append([dict(m) for m in messages])
        yield from self.chunks


def _seed_ready_doc(
    db_session: Session,
    *,
    kb_id: str,
    filename: str,
    parent_text: str,
    child_text: str,
    page: int,
    store: _FakeHybridStore,
    dense_score: float = 0.9,
    sparse_score: float = 4.0,
) -> tuple[KnowledgeSource, KnowledgeChunk]:
    src = KnowledgeSource(
        knowledge_base_id=kb_id,
        filename=filename,
        source_sha256=f"{kb_id}-{filename}".ljust(64, "0")[:64],
        artifact_path=f"kb:{kb_id}/{filename}",
        status="ready",
    )
    db_session.add(src)
    db_session.flush()

    parent = KnowledgeChunk(
        source_id=src.id,
        sequence=0,
        start_offset=0,
        end_offset=len(parent_text),
        content=parent_text,
        chunk_role="parent",
        page=page,
        block_type="text",
        locators=[{"page": page}],
    )
    db_session.add(parent)
    db_session.flush()

    child = KnowledgeChunk(
        source_id=src.id,
        sequence=1,
        start_offset=0,
        end_offset=len(child_text),
        content=child_text,
        chunk_role="child",
        parent_id=parent.id,
        page=page,
        block_type="text",
        locators=[{"page": page, "context_header": f"[{filename}]"}],
    )
    db_session.add(child)
    db_session.commit()

    store.upsert(
        records=[
            {
                "id": f"vec-{child.id}",
                "knowledge_base_id": kb_id,
                "embedding_model_id": "fake-embed-v1",
                "generation": 1,
                "source_id": src.id,
                "chunk_id": child.id,
                "content": child.content,
                "dense_score": dense_score,
                "sparse_score": sparse_score,
            }
        ]
    )
    return src, child


def test_search_endpoint_hybrid_dense_sparse_and_parent_expansion(
    client: TestClient,
    db_session: Session,
    user_factory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, headers = user_factory("search_owner", role=Role.uploader)
    kb_id = client.post(
        "/api/knowledge-bases", json={"name": "混合检索接口库"}, headers=headers
    ).json()["id"]

    kb = db_session.get(KnowledgeBase, kb_id)
    assert kb is not None
    kb.embedding_model_id = "fake-embed-v1"
    db_session.commit()

    store = _FakeHybridStore()
    _seed_ready_doc(
        db_session,
        kb_id=kb_id,
        filename="gpio.pdf",
        parent_text="完整父块：ESP32-S3 GPIO48 引脚用于板载 RGB LED 控制。",
        child_text="GPIO48 控制 RGB LED。",
        page=7,
        store=store,
        dense_score=0.91,
        sparse_score=6.2,
    )

    test_settings = make_test_settings(
        embedding_base_url="http://fake-embed.local/v1",
        embedding_api_key="fake-key",
        embedding_model="fake-embed-v1",
        embedding_dim=4,
        isolated_milvus_uri="http://fake-milvus:19530",
        isolated_milvus_collection="kb_search_col",
    )
    client.app.dependency_overrides[kb_api.get_settings] = lambda: test_settings  # type: ignore[attr-defined]
    monkeypatch.setattr(
        kb_api,
        "build_kb_search_retriever",
        lambda sess, cfg: KnowledgeRetriever(
            session=sess,
            embeddings=_FakeEmbeddings(dim=4),
            vector_store=store,
            settings=cfg,
        ),
    )

    # 默认 hybrid + expand_parents=true
    res_hybrid = client.get(
        f"/api/knowledge-bases/{kb_id}/search?q=GPIO48&expand_parents=true",
        headers=headers,
    )
    assert res_hybrid.status_code == 200
    items = res_hybrid.json()
    assert len(items) == 1
    assert items[0]["filename"] == "gpio.pdf"
    assert items[0]["dense_score"] == 0.91
    assert items[0]["sparse_score"] == 6.2
    assert items[0]["rrf_score"] is not None
    assert "完整父块" in items[0]["parent_content"]

    # mode=dense
    res_dense = client.get(
        f"/api/knowledge-bases/{kb_id}/search?q=GPIO48&mode=dense",
        headers=headers,
    )
    assert res_dense.status_code == 200
    assert res_dense.json()[0]["dense_score"] == 0.91
    assert res_dense.json()[0]["sparse_score"] is None


def test_chat_sse_rag_citations_persistence_and_revoked_access(
    client: TestClient,
    db_session: Session,
    user_factory,
) -> None:
    user_owner, owner_headers = user_factory("rag_owner", role=Role.uploader)
    user_member, member_headers = user_factory("rag_member", role=Role.viewer)

    kb_id = client.post(
        "/api/knowledge-bases", json={"name": "问答闭环库"}, headers=owner_headers
    ).json()["id"]
    kb = db_session.get(KnowledgeBase, kb_id)
    assert kb is not None
    kb.embedding_model_id = "fake-embed-v1"
    db_session.commit()

    # 授权 member 为 viewer
    assert (
        client.post(
            f"/api/knowledge-bases/{kb_id}/members",
            json={"user_id": user_member.id, "role": "viewer"},
            headers=owner_headers,
        ).status_code
        == 201
    )

    store = _FakeHybridStore()
    _seed_ready_doc(
        db_session,
        kb_id=kb_id,
        filename="deploy.md",
        parent_text="完整父块：生产环境启动 Celery Worker 需指定 -Q default。",
        child_text="启动 Celery Worker 需指定队列参数。",
        page=2,
        store=store,
    )

    sess_resp = client.post(
        "/api/chat/sessions",
        json={"title": "部署咨询", "knowledge_base_ids": [kb_id], "agent_mode": "rag"},
        headers=member_headers,
    )
    assert sess_resp.status_code == 201
    sess_id = sess_resp.json()["id"]

    llm = _StreamingFakeLLM(["启动 ", "Celery Worker ", "需指定队列参数【deploy.md · 第2页】。"])
    cfg = make_test_settings(embedding_model="fake-embed-v1", embedding_dim=4)
    retriever = KnowledgeRetriever(
        session=db_session,
        embeddings=_FakeEmbeddings(dim=4),
        vector_store=store,
        settings=cfg,
    )
    client.app.dependency_overrides[get_qa_service] = lambda: KnowledgeQAService(  # type: ignore[attr-defined]
        llm=llm,
        retriever=retriever,
        settings=cfg,
    )

    sse_resp = client.post(
        f"/api/chat/sessions/{sess_id}/messages",
        json={"content": "怎么启动 Celery Worker？"},
        headers=member_headers,
    )
    assert sse_resp.status_code == 200
    parsed = _parse_sse(sse_resp.text)
    names = [n for n, _ in parsed]
    assert names == ["citation", "token", "token", "token", "done"]
    done_data = parsed[-1][1]
    assert done_data["status"] == "generated"
    assert len(done_data["citations"]) == 1
    assert done_data["citations"][0]["filename"] == "deploy.md"
    assert "完整父块" in done_data["citations"][0]["parent_content"]

    # 验证历史消息已可靠持久化 citations
    msgs = client.get(f"/api/chat/sessions/{sess_id}/messages", headers=member_headers).json()
    assert len(msgs) == 2
    assert msgs[1]["role"] == "assistant"
    assert msgs[1]["citations"][0]["filename"] == "deploy.md"

    # 移除 member 权限后再次发消息必须返回 403
    assert (
        client.delete(
            f"/api/knowledge-bases/{kb_id}/members/{user_member.id}",
            headers=owner_headers,
        ).status_code
        == 204
    )
    denied = client.post(
        f"/api/chat/sessions/{sess_id}/messages",
        json={"content": "越权追问"},
        headers=member_headers,
    )
    assert denied.status_code == 403


def test_chat_react_mode_executes_tool_calling_and_legacy_override_still_works(
    client: TestClient,
    db_session: Session,
    user_factory,
) -> None:
    _, headers = user_factory("react_user", role=Role.uploader)
    kb_id = client.post(
        "/api/knowledge-bases", json={"name": "ReAct 测试库"}, headers=headers
    ).json()["id"]
    _seed_ready_doc(
        db_session,
        kb_id=kb_id,
        filename="react_guide.md",
        parent_text="完整父块：ReAct Agent 通过原生 Tool Calling 检索授权知识库。",
        child_text="ReAct Agent 使用原生 Tool Calling。",
        page=1,
        store=_FakeHybridStore(),
    )

    react_sess = client.post(
        "/api/chat/sessions",
        json={"title": "ReAct 闭环测试", "knowledge_base_ids": [kb_id], "agent_mode": "react"},
        headers=headers,
    ).json()["id"]

    turn = {"i": 0}

    def _scripted_react(messages, _tools):
        turn["i"] += 1
        if turn["i"] == 1:
            return ToolAwareResponse(
                reasoning_content="先检索知识库中的 Tool Calling 说明",
                tool_calls=[
                    ToolCallRequest(
                        id="call_1",
                        name="kb_hybrid_search",
                        args={"query": "Tool Calling"},
                    )
                ],
            )
        assert any(m.get("role") == "tool" for m in messages)
        return ToolAwareResponse(
            content="ReAct Agent 使用原生 Tool Calling 检索知识库【react_guide.md · 第1页】。"
        )

    client.app.dependency_overrides[get_tool_calling_llm] = lambda: CallableToolCallingLLMProvider(  # type: ignore[attr-defined]
        _scripted_react
    )
    res = client.post(
        f"/api/chat/sessions/{react_sess}/messages",
        json={"content": "ReAct Agent 如何检索？"},
        headers=headers,
    )
    assert res.status_code == 200
    events = _parse_sse(res.text)
    event_names = [n for n, _ in events]
    assert "thinking" in event_names
    assert "tool_call" in event_names
    assert "tool_result" in event_names
    assert "citation" in event_names
    assert "token" in event_names
    assert event_names[-1] == "done"
    assert events[-1][1]["status"] == "generated"
    assert len(events[-1][1]["tool_calls"]) == 1

    # 确认旧测试覆写 get_chat_model_fn 方式依然完全可用
    rag_sess = client.post(
        "/api/chat/sessions",
        json={"title": "兼容测试", "knowledge_base_ids": [], "agent_mode": "rag"},
        headers=headers,
    ).json()["id"]
    client.app.dependency_overrides[get_chat_model_fn] = lambda: (lambda _m: "兼容回答")  # type: ignore[attr-defined]
    res_ok = client.post(
        f"/api/chat/sessions/{rag_sess}/messages",
        json={"content": "你好"},
        headers=headers,
    )
    assert res_ok.status_code == 200
    assert "兼容回答" in res_ok.text
