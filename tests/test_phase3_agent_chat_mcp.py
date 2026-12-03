"""Phase 3 tests: Chat migration, ReAct loop + Thinking, Sandbox, Chat SSE API, and MCP."""

import importlib.util
import json
import subprocess
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.app.agent import run_react_agent
from backend.app.agent.sandbox import run_python_sandbox
from backend.app.agent.state import ToolSpec
from backend.app.api.chat import get_agent_model_fn
from backend.app.api.chat import router as chat_router
from backend.app.api.mcp_server import router as mcp_router
from backend.app.security import get_current_user
from backend.db.chat_models import ChatMessage, ChatSession
from backend.db.knowledge_models import (
    KbRole,
    KnowledgeBase,
    KnowledgeBaseMember,
    KnowledgeChunk,
    KnowledgeSource,
)
from backend.db.models import Role, User
from backend.db.session import get_db
from backend.db.wiki_models import WikiPage


def test_phase3_chat_migration_upgrade_and_downgrade():
    path = (
        Path(__file__).resolve().parents[1]
        / "migrations"
        / "versions"
        / "c0d1e2f3a4b5_phase3_chat_agent.py"
    )
    spec = importlib.util.spec_from_file_location("p3_mig", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        mod.op = Operations(MigrationContext.configure(conn))
        mod.upgrade()
        tables = set(inspect(conn).get_table_names())
        assert {"chat_session", "chat_message"}.issubset(tables)
        mod.downgrade()
        assert inspect(conn).get_table_names() == []
    engine.dispose()


def test_react_agent_multi_step_thinking_and_max_steps():
    calls = []

    def fake_search(query: str) -> dict:
        calls.append(query)
        return {
            "hits": [{"chunk_id": "c1", "content": "LVGL tick=5ms"}],
            "citations": [{"chunk_id": "c1", "filename": "lvgl.pdf", "page": 3}],
        }

    tools = [ToolSpec(name="kb_search", description="search", parameters={}, fn=fake_search)]
    turns = iter([
        '<think>需要先查 LVGL 时基</think>\n{"tool": "kb_search", "args": {"query": "LVGL tick"}}',
        "<think>已有结论</think>\nLVGL 默认时基为 5ms【lvgl.pdf · 第3页】。",
    ])
    res = run_react_agent("LVGL 时基是多少?", tools=tools, model_fn=lambda _m: next(turns))
    assert calls == ["LVGL tick"]
    assert "5ms" in res.answer
    assert "需要先查 LVGL 时基" in res.thinking_trace
    assert len(res.tool_calls) == 1
    assert res.citations == [{"chunk_id": "c1", "filename": "lvgl.pdf", "page": 3}]

    # max_steps=1 forces immediate synthesis even if model outputs tool JSON
    res_capped = run_react_agent(
        "q",
        tools=tools,
        model_fn=lambda _m: '{"tool": "kb_search", "args": {"query": "x"}}',
        max_steps=1,
    )
    assert res_capped.tool_calls == []


def test_python_sandbox_builds_isolated_docker_command():
    captured = {}

    def fake_runner(cmd, **kwargs):
        captured["cmd"] = cmd
        return subprocess.CompletedProcess(cmd, 0, stdout="42\n", stderr="")

    res = run_python_sandbox(
        "print(42)",
        data_files={"../evil.csv": b"a,b\n1,2\n"},
        runner=fake_runner,
    )
    assert res.exit_code == 0
    assert res.stdout.strip() == "42"
    assert "--network=none" in captured["cmd"]
    assert "--read-only" in captured["cmd"]


def test_chat_sse_and_mcp_server_with_kb_isolation():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    KnowledgeBase.__table__.create(engine)
    KnowledgeBaseMember.__table__.create(engine)
    KnowledgeSource.__table__.create(engine)
    KnowledgeChunk.__table__.create(engine)
    WikiPage.__table__.create(engine)
    ChatSession.__table__.create(engine)
    ChatMessage.__table__.create(engine)

    with Session(engine) as s:
        s.add_all([
            KnowledgeBase(id="kb1", name="KB1", created_by="u1", tenant_id="t1"),
            KnowledgeBase(id="kb2", name="KB2", created_by="u2", tenant_id="t2"),
            KnowledgeBaseMember(knowledge_base_id="kb1", user_id="u1", role=KbRole.viewer),
            KnowledgeSource(
                id="s1",
                knowledge_base_id="kb1",
                filename="guide.md",
                source_sha256="a" * 64,
                artifact_path="p",
            ),
            KnowledgeChunk(
                id="c1",
                source_id="s1",
                sequence=0,
                start_offset=0,
                end_offset=20,
                content="ESP32-S3 GPIO48 LED",
                locators=[],
            ),
            WikiPage(
                id="w1",
                knowledge_base_id="kb1",
                slug="gpio-guide",
                title="GPIO Guide",
                page_type="concept",
                content="# GPIO48\nRGB LED",
                version=1,
                evidence_refs=["c1"],
            ),
        ])
        s.commit()

    app = FastAPI()
    app.include_router(chat_router, prefix="/api")
    app.include_router(mcp_router, prefix="/api")

    def get_session():
        with Session(engine) as s:
            yield s

    user = User(id="u1", username="u1", role=Role.viewer, tenant_id="t1", disabled=False)
    app.dependency_overrides[get_db] = get_session
    app.dependency_overrides[get_current_user] = lambda: user

    turns = iter([
        '<think>检索 GPIO48</think>\n{"tool": "kb_search", "args": {"query": "GPIO48"}}',
        "GPIO48 连接 RGB LED。",
    ])
    app.dependency_overrides[get_agent_model_fn] = lambda: (lambda _msgs: next(turns))

    client = TestClient(app)

    # Cross-tenant KB session creation rejected
    assert (
        client.post(
            "/api/chat/sessions", json={"title": "x", "knowledge_base_ids": ["kb2"]}
        ).status_code
        == 403
    )

    sess_resp = client.post(
        "/api/chat/sessions", json={"title": "ESP32", "knowledge_base_ids": ["kb1"]}
    )
    assert sess_resp.status_code == 201
    sid = sess_resp.json()["id"]

    sse_resp = client.post(f"/api/chat/sessions/{sid}/messages", json={"content": "GPIO48?"})
    assert sse_resp.status_code == 200
    body = sse_resp.text
    assert "event: thinking" in body
    assert "event: tool_call" in body
    assert "event: citation" in body
    assert "event: token" in body
    assert "event: done" in body

    msgs = client.get(f"/api/chat/sessions/{sid}/messages").json()
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    assert "GPIO48" in msgs[1]["content"]
    assert msgs[1]["citations"][0]["chunk_id"] == "c1"

    # MCP endpoints
    tools_resp = client.post("/api/mcp", json={"id": 1, "method": "tools/list"})
    assert len(tools_resp.json()["result"]["tools"]) == 2

    mcp_search = client.post(
        "/api/mcp",
        json={
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "search_knowledge_base",
                "arguments": {"knowledge_base_id": "kb1", "query": "GPIO48"},
            },
        },
    )
    assert mcp_search.status_code == 200
    assert mcp_search.json()["result"]["items"][0]["chunk_id"] == "c1"

    mcp_wiki = client.post(
        "/api/mcp",
        json={
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "query_wiki",
                "arguments": {"knowledge_base_id": "kb1", "slug": "gpio-guide"},
            },
        },
    )
    assert mcp_wiki.status_code == 200
    assert json.loads(json.dumps(mcp_wiki.json()))["result"]["title"] == "GPIO Guide"

    # Cross-tenant MCP blocked
    mcp_forbidden = client.post(
        "/api/mcp",
        json={
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "search_knowledge_base",
                "arguments": {"knowledge_base_id": "kb2", "query": "x"},
            },
        },
    )
    assert mcp_forbidden.status_code == 403

    client.close()
    engine.dispose()
