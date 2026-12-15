"""二期 Extension-1 单元测试：ToolCallingLLMProvider、限权工具集、Docker 沙箱与 ReAct 引擎。"""

from __future__ import annotations

import subprocess
from collections.abc import Iterator, Mapping, Sequence
from types import SimpleNamespace
from typing import Any, cast

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from sqlalchemy.orm import Session

from backend.app.core.observability import LLM_CALLS_TOTAL
from backend.app.core.ports import (
    ToolAwareResponse,
    ToolCallingLLMProvider,
    ToolCallRequest,
    ToolDefinition,
)
from backend.app.services.agent import (
    EvidenceCollector,
    ReActAgentRunner,
    build_agent_tools,
    run_python_sandbox,
)
from backend.app.services.graph_rag import MySQLGraphStore
from backend.app.services.qa.llm_adapter import (
    CallableToolCallingLLMProvider,
    LangChainLLMProvider,
    _to_langchain_messages,
)
from backend.app.services.retrieval import HybridGraphRetriever
from backend.db.knowledge_models import KnowledgeBase, KnowledgeChunk, KnowledgeSource
from tests.conftest import make_test_settings
from tests.test_hybrid_retriever import _FakeEmbeddings, _FakeHybridStore


def _seed_kb_with_parent_and_children(
    db_session: Session,
    *,
    name: str,
    tenant_id: str | None = "t1",
    graph_enabled: bool = False,
    status: str = "ready",
    store: _FakeHybridStore | None = None,
) -> tuple[KnowledgeBase, KnowledgeSource, KnowledgeChunk, list[KnowledgeChunk]]:
    kb = KnowledgeBase(
        name=name,
        created_by="u1",
        tenant_id=tenant_id,
        embedding_model_id="fake-embed-v1",
        retrieval_config={"graph_enabled": graph_enabled, "graph_hops": 2},
    )
    db_session.add(kb)
    db_session.flush()

    src = KnowledgeSource(
        knowledge_base_id=kb.id,
        filename=f"{name}.md",
        source_sha256=f"{kb.id}-{name}".ljust(64, "0")[:64],
        artifact_path=f"kb:{kb.id}/{name}.md",
        status=status,
    )
    db_session.add(src)
    db_session.flush()

    parent = KnowledgeChunk(
        source_id=src.id,
        sequence=0,
        start_offset=0,
        end_offset=80,
        content=f"完整父块({name})：包含前导说明、核心配置与收尾规范。",
        chunk_role="parent",
        page=3,
        block_type="text",
        locators=[{"page": 3}],
    )
    db_session.add(parent)
    db_session.flush()

    children: list[KnowledgeChunk] = []
    for seq, text in [
        (1, f"{name} 第一段：初始化环境。"),
        (2, f"{name} 第二段：核心参数 MILVUS_URI 配置。"),
        (3, f"{name} 第三段：健康检查验证。"),
    ]:
        child = KnowledgeChunk(
            source_id=src.id,
            sequence=seq,
            start_offset=seq * 10,
            end_offset=seq * 10 + len(text),
            content=text,
            chunk_role="child",
            parent_id=parent.id,
            page=3,
            block_type="text",
            locators=[{"page": 3}],
        )
        db_session.add(child)
        children.append(child)
    db_session.commit()

    if store is not None and status == "ready":
        store.upsert(
            records=[
                {
                    "id": f"vec-{c.id}",
                    "knowledge_base_id": kb.id,
                    "embedding_model_id": "fake-embed-v1",
                    "generation": 1,
                    "source_id": src.id,
                    "chunk_id": c.id,
                    "content": c.content,
                    "dense_score": 0.9 - i * 0.1,
                    "sparse_score": 5.0 - i * 0.5,
                }
                for i, c in enumerate(children)
            ]
        )

    return kb, src, parent, children


def test_langchain_tool_calling_adapter_and_metrics() -> None:
    assert hasattr(ToolCallingLLMProvider, "invoke_with_tools")

    lc_msgs = _to_langchain_messages(
        [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "hi"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"id": "c1", "name": "kb_hybrid_search", "args": {"query": "x"}}],
            },
            {"role": "tool", "tool_call_id": "c1", "name": "kb_hybrid_search", "content": "{}"},
        ]
    )
    assert isinstance(lc_msgs[0], SystemMessage)
    assert isinstance(lc_msgs[1], HumanMessage)
    assert isinstance(lc_msgs[2], AIMessage)
    assert lc_msgs[2].tool_calls[0]["name"] == "kb_hybrid_search"
    assert isinstance(lc_msgs[3], ToolMessage) and lc_msgs[3].tool_call_id == "c1"

    class _BoundFake:
        def __init__(self, *, should_fail: bool = False) -> None:
            self.should_fail = should_fail

        def invoke(self, _msgs: Any) -> Any:
            if self.should_fail:
                raise RuntimeError("bind invoke error")
            return SimpleNamespace(
                content="<think>先思考</think>准备调工具",
                additional_kwargs={"reasoning_content": "原生推理"},
                tool_calls=[
                    {"id": "tc_1", "name": "kb_hybrid_search", "args": '{"query": "gpio"}'},
                ],
                invalid_tool_calls=[{"id": "bad_1", "name": "x", "args": "{bad"}],
            )

    class _ModelFake:
        model_name = "test-tc-model"

        def __init__(self, *, should_fail: bool = False) -> None:
            self.should_fail = should_fail
            self.bound_schemas: list[Any] = []
            self.bound_choice: str | None = None

        def bind_tools(self, schemas: Sequence[Any], **kwargs: Any) -> _BoundFake:
            self.bound_schemas = list(schemas)
            self.bound_choice = kwargs.get("tool_choice")
            return _BoundFake(should_fail=self.should_fail)

        def invoke(self, _msgs: Any) -> Any:
            return SimpleNamespace(content="直接回复", additional_kwargs={}, tool_calls=[])

    ok_before = LLM_CALLS_TOTAL.labels(model="test-tc-model", status="ok")._value.get()
    err_before = LLM_CALLS_TOTAL.labels(model="test-tc-model", status="error")._value.get()

    model = _ModelFake()
    provider = LangChainLLMProvider(cast(BaseChatModel, model))
    tdef = ToolDefinition(
        name="kb_hybrid_search",
        description="search",
        parameters_schema={"type": "object", "properties": {"query": {"type": "string"}}},
    )
    resp = provider.invoke_with_tools(
        [{"role": "user", "content": "q"}], [tdef], tool_choice="auto"
    )
    assert model.bound_choice == "auto"
    assert model.bound_schemas[0]["function"]["name"] == "kb_hybrid_search"
    assert resp.content == "准备调工具"
    assert resp.reasoning_content == "原生推理\n先思考"
    assert len(resp.tool_calls) == 1
    assert resp.tool_calls[0].args == {"query": "gpio"}
    assert len(resp.invalid_tool_calls) == 1

    # 无工具调用不走 bind_tools
    plain_resp = provider.invoke_with_tools([{"role": "user", "content": "q"}], [])
    assert plain_resp.content == "直接回复"

    fail_provider = LangChainLLMProvider(cast(BaseChatModel, _ModelFake(should_fail=True)))
    with pytest.raises(RuntimeError, match="bind invoke error"):
        fail_provider.invoke_with_tools([{"role": "user", "content": "q"}], [tdef])

    assert (
        LLM_CALLS_TOTAL.labels(model="test-tc-model", status="ok")._value.get() == ok_before + 2
    )
    assert (
        LLM_CALLS_TOTAL.labels(model="test-tc-model", status="error")._value.get()
        == err_before + 1
    )


def test_agent_tools_enforce_kb_isolation_ready_status_and_neighbor_paging(
    db_session: Session,
) -> None:
    store = _FakeHybridStore()
    kb_auth, src_auth, _, children_auth = _seed_kb_with_parent_and_children(
        db_session,
        name="授权图谱库",
        tenant_id="t1",
        graph_enabled=True,
        status="ready",
        store=store,
    )
    kb_nograph, _, _, _ = _seed_kb_with_parent_and_children(
        db_session,
        name="授权无图谱库",
        tenant_id="t1",
        graph_enabled=False,
        status="ready",
        store=store,
    )
    # 同一授权库下的未就绪来源与跨租户未授权库，均不得泄露
    _, src_pending, _, _ = _seed_kb_with_parent_and_children(
        db_session,
        name="未就绪库",
        tenant_id="t1",
        graph_enabled=True,
        status="parsing",
        store=store,
    )
    kb_other, src_other, _, _ = _seed_kb_with_parent_and_children(
        db_session,
        name="跨租户秘密库",
        tenant_id="t2",
        graph_enabled=True,
        status="ready",
        store=store,
    )

    gstore = MySQLGraphStore(db_session)
    gstore.save_chunk_graph(
        knowledge_base_id=kb_auth.id,
        source_id=src_auth.id,
        chunk_id=children_auth[1].id,
        entities=[
            {"title": "MILVUS_URI", "type": "Config", "description": "向量库连接地址"},
            {"title": "Docker", "type": "Product", "description": "容器运行时"},
        ],
        relations=[
            {"source": "MILVUS_URI", "target": "Docker", "description": "配置于", "strength": 9}
        ],
    )
    # 即使未授权库或未开启图谱的库写入同名实体，也不得被查出
    gstore.save_chunk_graph(
        knowledge_base_id=kb_nograph.id,
        source_id=src_auth.id,
        chunk_id=children_auth[0].id,
        entities=[{"title": "MILVUS_URI", "type": "Config", "description": "禁止泄露"}],
        relations=[],
    )
    db_session.commit()

    settings = make_test_settings(embedding_model="fake-embed-v1", embedding_dim=4)
    retriever = HybridGraphRetriever(
        session=db_session,
        embeddings=_FakeEmbeddings(dim=4),
        vector_store=store,
        graph_store=gstore,
        settings=settings,
    )
    tools = {
        t.definition.name: t
        for t in build_agent_tools(
            session=db_session,
            authorized_kb_ids=[kb_auth.id, kb_nograph.id],
            settings=settings,
            retriever=retriever,
            graph_store=gstore,
        )
    }

    # 默认不注册外部工具
    assert set(tools.keys()) == {
        "kb_hybrid_search",
        "kb_graph_explore",
        "kb_source_neighbor_chunks",
    }

    # 参数 Schema 严禁暴露 knowledge_base_id / tenant_id
    for tool in tools.values():
        props = tool.definition.parameters_schema.get("properties", {})
        assert "knowledge_base_id" not in props
        assert "knowledge_base_ids" not in props
        assert "tenant_id" not in props

    # 1. kb_hybrid_search 忽略伪造 kb_id，仅搜授权库
    search_res = tools["kb_hybrid_search"].execute(
        {"query": "MILVUS_URI", "top_k": 5, "knowledge_base_id": kb_other.id}
    )
    assert search_res.public_output["hit_count"] >= 1
    assert all(
        c.knowledge_base_id in {kb_auth.id, kb_nograph.id} for c in search_res.citations
    )
    assert all(c.knowledge_base_id != kb_other.id for c in search_res.citations)

    # 2. kb_graph_explore 仅检索开启 graph_enabled 的授权 KB
    graph_res = tools["kb_graph_explore"].execute({"entity_or_query": "MILVUS_URI", "hops": 2})
    assert graph_res.public_output["triple_count"] == 1
    assert graph_res.graph_triples[0]["source"] == "MILVUS_URI"
    assert all(c.knowledge_base_id == kb_auth.id for c in graph_res.citations)
    assert all(c.retrieval_channels == ["graph"] for c in graph_res.citations)

    # 3. kb_source_neighbor_chunks 跳过 parent 切片并拒绝未就绪/越权 source_id
    nbr_res = tools["kb_source_neighbor_chunks"].execute(
        {"source_id": src_auth.id, "sequence": 2, "window": 1}
    )
    seqs = [item["sequence"] for item in nbr_res.public_output["chunks"]]
    assert seqs == [1, 2, 3]  # 自动跳过 sequence=0 的 parent 切片
    assert all(c.retrieval_channels == ["neighbor"] for c in nbr_res.citations)

    denied_other = tools["kb_source_neighbor_chunks"].execute(
        {"source_id": src_other.id, "sequence": 1}
    )
    denied_pending = tools["kb_source_neighbor_chunks"].execute(
        {"source_id": src_pending.id, "sequence": 1}
    )
    assert denied_other.public_output["error"] == denied_pending.public_output["error"]
    assert denied_other.public_output["chunks"] == []


def test_optional_web_search_ssrf_rate_limit_and_docker_sandbox(db_session: Session) -> None:
    settings = make_test_settings(
        web_search_enabled=True,
        web_search_allowed_domains=["docs.python.org"],
        web_search_max_calls_per_turn=1,
        sandbox_enabled=True,
        sandbox_docker_image="python:3.11-slim",
        sandbox_timeout_sec=10,
    )

    def _fake_web(query: str, limit: int) -> list[dict[str, str]]:
        _ = (query, limit)
        return [
            {"title": "内网地址", "url": "http://127.0.0.1:8000/secret", "snippet": "blocked"},
            {"title": "元数据", "url": "http://169.254.169.254/latest", "snippet": "blocked"},
            {"title": "未授权域", "url": "https://evil.example.com/a", "snippet": "blocked"},
            {"title": "白名单", "url": "https://docs.python.org/3/", "snippet": "valid doc"},
        ]

    recorded_cmds: list[list[str]] = []

    def _fake_subprocess(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        recorded_cmds.append(cmd)
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="42\n", stderr="")

    tools = {
        t.definition.name: t
        for t in build_agent_tools(
            session=db_session,
            authorized_kb_ids=[],
            settings=settings,
            web_search_fn=_fake_web,
            sandbox_runner=_fake_subprocess,
        )
    }
    assert "web_search" in tools and "python_sandbox" in tools

    web_1 = tools["web_search"].execute({"query": "python docs", "max_results": 5})
    assert web_1.public_output["result_count"] == 1
    assert web_1.public_output["results"][0]["url"] == "https://docs.python.org/3/"
    assert web_1.citations == []  # 外部网页不混入 KB 引用池

    # 超出单轮频控上限
    web_2 = tools["web_search"].execute({"query": "second call"})
    assert "上限" in web_2.public_output["error"]

    # Docker 沙箱强制隔离参数校验
    sb = tools["python_sandbox"].execute({"code": "print(6 * 7)"})
    assert sb.public_output["exit_code"] == 0
    assert sb.public_output["stdout"] == "42\n"
    assert "--network=none" in recorded_cmds[0]
    assert "--read-only" in recorded_cmds[0]
    assert "--cap-drop=ALL" in recorded_cmds[0]
    assert "--security-opt=no-new-privileges" in recorded_cmds[0]
    assert "-I" in recorded_cmds[0]

    # 超时与空代码保护
    def _timeout_runner(*_args: Any, **_kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd="docker", timeout=5, output="partial")

    t_res = run_python_sandbox("while True: pass", timeout_sec=5, runner=_timeout_runner)
    assert t_res.timed_out is True and t_res.exit_code == 124
    empty_res = run_python_sandbox("   ")
    assert empty_res.exit_code == 1


def test_react_runner_multi_step_parallel_calls_circuit_breaker_and_degradation(
    db_session: Session,
) -> None:
    store = _FakeHybridStore()
    kb, src, _, _ = _seed_kb_with_parent_and_children(
        db_session, name="引擎测试库", graph_enabled=False, status="ready", store=store
    )
    settings = make_test_settings(
        agent_max_steps=3,
        embedding_model="fake-embed-v1",
        embedding_dim=4,
    )
    retriever = HybridGraphRetriever(
        session=db_session,
        embeddings=_FakeEmbeddings(dim=4),
        vector_store=store,
        settings=settings,
    )
    tools = build_agent_tools(
        session=db_session,
        authorized_kb_ids=[kb.id],
        settings=settings,
        retriever=retriever,
    )

    # 场景 1：同一步并行调用同名工具 + 邻接翻页 + 引用去重编号
    step_idx = {"n": 0}

    def _multi_step_llm(
        messages: list[dict[str, Any]],
        _tdefs: Sequence[ToolDefinition],
    ) -> ToolAwareResponse:
        step_idx["n"] += 1
        if step_idx["n"] == 1:
            return ToolAwareResponse(
                content="先并行检索两个关键词",
                reasoning_content="需要核实 MILVUS_URI 与健康检查",
                tool_calls=[
                    ToolCallRequest(
                        id="c_a",
                        name="kb_hybrid_search",
                        args={"query": "MILVUS_URI", "top_k": 2},
                    ),
                    ToolCallRequest(
                        id="c_b",
                        name="kb_hybrid_search",
                        args={"query": "健康检查", "top_k": 2},
                    ),
                ],
            )
        if step_idx["n"] == 2:
            assert any(m.get("tool_call_id") == "c_a" for m in messages)
            assert any(m.get("tool_call_id") == "c_b" for m in messages)
            return ToolAwareResponse(
                tool_calls=[
                    ToolCallRequest(
                        id="c_nbr",
                        name="kb_source_neighbor_chunks",
                        args={"source_id": src.id, "sequence": 2, "window": 1},
                    )
                ]
            )
        # Step 3（达到 max_steps=3）：强制禁用工具收敛
        assert _tdefs == []
        return ToolAwareResponse(
            content="收敛答案：核心参数为 MILVUS_URI【引擎测试库.md · 第3页】。"
        )

    runner = ReActAgentRunner(
        llm=CallableToolCallingLLMProvider(_multi_step_llm),
        tools=tools,
        authorized_kb_ids=[kb.id],
        settings=settings,
        token_chunk_size=12,
    )
    events = list(runner.stream_answer(query="MILVUS_URI 配置是什么？"))
    names = [e["event"] for e in events]
    assert names[0] == "thinking"
    assert names.count("tool_call") == 3
    assert names.count("tool_result") == 3
    assert names[-1] == "done"

    done_data = events[-1]["data"]
    assert done_data["status"] == "generated"
    assert done_data["retrieval_meta"]["max_steps_reached"] is True
    assert done_data["retrieval_meta"]["steps"] == 3
    # 验证同 chunk 去重且 index 连续递增
    cit_ids = [c["chunk_id"] for c in done_data["citations"]]
    assert len(cit_ids) == len(set(cit_ids))
    assert [c["index"] for c in done_data["citations"]] == list(range(1, len(cit_ids) + 1))

    # 场景 2：支持 stream() 的 Provider 在步数熔断时走真流式收敛，且工具异常受控降级
    class _StreamCapableProvider:
        def invoke_with_tools(
            self,
            messages: Sequence[Mapping[str, Any]],
            tools: Sequence[ToolDefinition],
            *,
            tool_choice: str | None = None,
        ) -> ToolAwareResponse:
            _ = (messages, tools, tool_choice)
            return ToolAwareResponse(
                tool_calls=[ToolCallRequest(id="c_bad", name="nonexistent_tool", args={})]
            )

        def stream(self, messages: Sequence[Mapping[str, Any]]) -> Iterator[str]:
            _ = messages
            yield "流式"
            yield "收敛答案"

    runner_stream = ReActAgentRunner(
        llm=_StreamCapableProvider(),
        tools=tools,
        authorized_kb_ids=[kb.id],
        settings=make_test_settings(agent_max_steps=2),
    )
    ev2 = list(runner_stream.stream_answer(query="test"))
    assert ev2[0]["event"] == "tool_call"
    assert ev2[1]["event"] == "tool_result"
    assert "不可用" in ev2[1]["data"]["output"]["error"]
    assert [e["data"]["delta"] for e in ev2 if e["event"] == "token"] == ["流式", "收敛答案"]
    assert ev2[-1]["data"]["answer"] == "流式收敛答案"

    # 场景 3：LLM 异常且无任何证据时返回 failed，有证据时返回 retrieval_only
    collector = EvidenceCollector()
    assert collector.citation_count() == 0

    def _boom(_msgs: Any, _tdefs: Any) -> ToolAwareResponse:
        raise RuntimeError("secret-provider-error")

    runner_fail = ReActAgentRunner(
        llm=CallableToolCallingLLMProvider(_boom),
        tools=tools,
        authorized_kb_ids=[kb.id],
        settings=settings,
    )
    ev_fail = list(runner_fail.stream_answer(query="test"))
    assert [e["event"] for e in ev_fail] == ["error", "done"]
    assert ev_fail[-1]["data"]["status"] == "failed"
    assert "secret-provider-error" not in ev_fail[-1]["data"]["answer"]

    # 场景 4：invalid_tool_calls 重试 -> 工具异常捕获 -> 后续生成空响应时降级 retrieval_only
    retry_state = {"n": 0}

    def _invalid_then_empty(_msgs: Any, _tdefs: Any) -> ToolAwareResponse:
        retry_state["n"] += 1
        if retry_state["n"] == 1:
            return ToolAwareResponse(
                content="",
                invalid_tool_calls=[{"id": "bad", "name": "kb_hybrid_search", "error": "bad json"}],
            )
        if retry_state["n"] == 2:
            return ToolAwareResponse(
                tool_calls=[
                    ToolCallRequest(
                        id="c_ok", name="kb_hybrid_search", args={"query": "MILVUS_URI"}
                    ),
                    ToolCallRequest(id="c_err", name="broken_tool", args={}),
                ]
            )
        return ToolAwareResponse(content="")

    from backend.app.services.agent import AgentTool
    from backend.app.services.retrieval import CitationItem

    broken_tool = AgentTool(
        definition=ToolDefinition(
            name="broken_tool",
            description="raises",
            parameters_schema={"type": "object", "properties": {}},
        ),
        execute=lambda _args: (_ for _ in ()).throw(RuntimeError("tool-boom")),
    )
    runner_retry = ReActAgentRunner(
        llm=CallableToolCallingLLMProvider(_invalid_then_empty),
        tools=[*tools, broken_tool],
        authorized_kb_ids=[kb.id],
        settings=make_test_settings(agent_max_steps=5),
    )
    ev_retry = list(
        runner_retry.stream_answer(
            query="MILVUS_URI",
            history=[{"role": "user", "content": "前情"}, {"role": "assistant", "content": "好"}],
        )
    )
    assert any(
        e["event"] == "tool_result" and "RuntimeError" in str(e["data"]["output"].get("error", ""))
        for e in ev_retry
    )
    assert ev_retry[-1]["data"]["status"] == "retrieval_only"
    assert ev_retry[-1]["data"]["error_code"] == "GENERATION_FAILED"
    assert "已收集" in ev_retry[-1]["data"]["answer"]

    # 场景 5：EvidenceCollector 跨工具三元组权重合并与去重
    c1 = CitationItem(
        index=1,
        chunk_id="ck1",
        source_id="s1",
        knowledge_base_id="kb1",
        filename="a.md",
        page=1,
        sequence=1,
        content="text",
        score=0.5,
        retrieval_channels=["dense"],
    )
    c2 = CitationItem(
        index=1,
        chunk_id="ck1",
        source_id="s1",
        knowledge_base_id="kb1",
        filename="a.md",
        page=1,
        sequence=1,
        content="text",
        parent_content="parent",
        score=0.9,
        retrieval_channels=["graph"],
    )
    assert (
        len(
            collector.absorb(
                citations=[c1],
                graph_triples=[
                    {
                        "source": "A",
                        "relation": "依赖",
                        "target": "B",
                        "weight": 3.0,
                        "source_chunk_ids": ["ck1"],
                    }
                ],
            )
        )
        == 1
    )
    assert (
        len(
            collector.absorb(
                citations=[c2],
                graph_triples=[
                    {
                        "source": "A",
                        "relation": "依赖",
                        "target": "B",
                        "weight": 8.0,
                        "source_chunk_ids": ["ck2"],
                    }
                ],
            )
        )
        == 0
    )
    assert collector.all_citations()[0]["retrieval_channels"] == ["dense", "graph"]
    assert collector.all_triples()[0]["weight"] == 8.0
    assert collector.all_triples()[0]["source_chunk_ids"] == ["ck1", "ck2"]
    assert "A —[依赖]→ B" in collector.graph_summary()
