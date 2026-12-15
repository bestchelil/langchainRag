"""二期 Extension-1 端到端 API 集成测试（Zero-network，Mock ToolCallingLLMProvider）。"""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from backend.app.api.chat import get_tool_calling_llm
from backend.app.core.ports import ToolAwareResponse, ToolCallRequest
from backend.app.services.graph_rag import MySQLGraphStore
from backend.app.services.qa import CallableToolCallingLLMProvider
from backend.db.knowledge_models import KbRole, KnowledgeBase, KnowledgeBaseMember
from backend.db.models import Role
from tests.test_agent_tools_and_runner import _seed_kb_with_parent_and_children
from tests.test_chat_and_search_api import _parse_sse
from tests.test_hybrid_retriever import _FakeHybridStore


def test_chat_react_e2e_multi_tool_persistence_and_kb_revocation(
    client: TestClient,
    db_session: Session,
    user_factory,
    tenant_factory,
) -> None:
    t1 = tenant_factory("react-e2e-t1")
    t2 = tenant_factory("react-e2e-t2")
    _, owner_headers = user_factory("react_e2e_owner", role=Role.uploader, tenant_id=t1.id)
    viewer_user, viewer_headers = user_factory(
        "react_e2e_viewer", role=Role.viewer, tenant_id=t1.id
    )

    store = _FakeHybridStore()
    kb_graph = KnowledgeBase(
        name="图谱规范库",
        created_by=viewer_user.id,
        tenant_id=t1.id,
        embedding_model_id="fake-embed-v1",
        retrieval_config={"graph_enabled": True, "graph_hops": 2},
    )
    db_session.add(kb_graph)
    db_session.flush()
    db_session.add(
        KnowledgeBaseMember(
            knowledge_base_id=kb_graph.id,
            user_id=viewer_user.id,
            role=KbRole.viewer,
        )
    )
    db_session.flush()

    _, src_ready, _, children_ready = _seed_kb_with_parent_and_children(
        db_session,
        name="架构文档",
        tenant_id=t1.id,
        graph_enabled=True,
        status="ready",
        store=store,
    )
    # 将种子来源归属至已赋权的 kb_graph
    src_ready.knowledge_base_id = kb_graph.id
    db_session.flush()

    # 同租户授权 owner 为 kb_graph 的 owner 以便后续移除 viewer 权限
    owner_user_row = db_session.query(type(viewer_user)).filter_by(username="react_e2e_owner").one()
    db_session.add(
        KnowledgeBaseMember(
            knowledge_base_id=kb_graph.id,
            user_id=owner_user_row.id,
            role=KbRole.owner,
        )
    )

    # 跨租户未授权库（绝不可被模型越权访问）
    _, src_cross, _, _ = _seed_kb_with_parent_and_children(
        db_session,
        name="外租户绝密库",
        tenant_id=t2.id,
        graph_enabled=True,
        status="ready",
        store=store,
    )

    gstore = MySQLGraphStore(db_session)
    gstore.save_chunk_graph(
        knowledge_base_id=kb_graph.id,
        source_id=src_ready.id,
        chunk_id=children_ready[1].id,
        entities=[
            {"title": "ReActAgent", "type": "Product", "description": "原生工具代理"},
            {"title": "MySQLGraphStore", "type": "Product", "description": "图谱存储"},
        ],
        relations=[
            {
                "source": "ReActAgent",
                "target": "MySQLGraphStore",
                "description": "探索子图",
                "strength": 10,
            }
        ],
    )
    db_session.commit()

    # 创建 react 会话
    sess_resp = client.post(
        "/api/chat/sessions",
        json={"title": "ReAct 端到端", "knowledge_base_ids": [kb_graph.id], "agent_mode": "react"},
        headers=viewer_headers,
    )
    assert sess_resp.status_code == 201
    session_id = sess_resp.json()["id"]

    round_state = {"step": 0}

    def _e2e_llm(messages, tools):
        round_state["step"] += 1
        tool_names = {t.name for t in tools}
        assert tool_names == {"kb_hybrid_search", "kb_graph_explore", "kb_source_neighbor_chunks"}
        if round_state["step"] == 1:
            return ToolAwareResponse(
                reasoning_content="先使用混合检索与图谱探索工具获取证据",
                tool_calls=[
                    ToolCallRequest(
                        id="e2e_1",
                        name="kb_hybrid_search",
                        args={"query": "核心参数", "top_k": 3},
                    ),
                    ToolCallRequest(
                        id="e2e_2",
                        name="kb_graph_explore",
                        args={"entity_or_query": "ReActAgent", "hops": 2},
                    ),
                ],
            )
        if round_state["step"] == 2:
            # 模拟模型尝试越权读取跨租户 source_id，以及读取已授权文档的相邻切片
            return ToolAwareResponse(
                reasoning_content="继续查证相邻切片，并验证越权拦截",
                tool_calls=[
                    ToolCallRequest(
                        id="e2e_3",
                        name="kb_source_neighbor_chunks",
                        args={"source_id": src_ready.id, "sequence": 2, "window": 1},
                    ),
                    ToolCallRequest(
                        id="e2e_4",
                        name="kb_source_neighbor_chunks",
                        args={"source_id": src_cross.id, "sequence": 1, "window": 1},
                    ),
                ],
            )
        assert any(m.get("role") == "tool" for m in messages)
        return ToolAwareResponse(
            content=(
                "ReActAgent 通过 MySQLGraphStore 探索子图并结合原文核心参数作答"
                f"【{src_ready.filename} · 第3页】。"
            )
        )

    client.app.dependency_overrides[get_tool_calling_llm] = lambda: CallableToolCallingLLMProvider(  # type: ignore[attr-defined]
        _e2e_llm
    )

    sse_resp = client.post(
        f"/api/chat/sessions/{session_id}/messages",
        json={"content": "ReActAgent 依赖什么组件？"},
        headers=viewer_headers,
    )
    assert sse_resp.status_code == 200
    events = _parse_sse(sse_resp.text)
    ev_names = [n for n, _ in events]
    assert "thinking" in ev_names
    assert ev_names.count("tool_call") == 4
    assert ev_names.count("tool_result") == 4
    assert "citation" in ev_names
    assert "token" in ev_names
    assert ev_names[-1] == "done"

    done_payload = events[-1][1]
    assert done_payload["status"] == "generated"
    assert "ReActAgent" in done_payload["answer"]
    assert len(done_payload["tool_calls"]) == 4
    assert done_payload["tool_calls"][3]["output"]["chunks"] == []
    assert "未找到" in done_payload["tool_calls"][3]["output"]["error"]
    assert len(done_payload["graph_triples"]) == 1
    assert done_payload["graph_triples"][0]["source"] == "ReActAgent"
    assert all(c["knowledge_base_id"] == kb_graph.id for c in done_payload["citations"])

    # 验证 GET /messages 持久化与返回完整字段
    msgs = client.get(f"/api/chat/sessions/{session_id}/messages", headers=viewer_headers).json()
    assert len(msgs) == 2
    bot_msg = msgs[1]
    assert bot_msg["role"] == "assistant"
    assert "先使用混合检索" in (bot_msg["thinking_trace"] or "")
    assert len(bot_msg["tool_calls"]) == 4
    assert len(bot_msg["citations"]) >= 1
    assert len(bot_msg["graph_triples"]) == 1

    # 移除成员权限后，再次发消息必须被 403 拦截
    del_member = client.delete(
        f"/api/knowledge-bases/{kb_graph.id}/members/{viewer_user.id}",
        headers=owner_headers,
    )
    assert del_member.status_code == 204
    denied = client.post(
        f"/api/chat/sessions/{session_id}/messages",
        json={"content": "越权追问"},
        headers=viewer_headers,
    )
    assert denied.status_code == 403
