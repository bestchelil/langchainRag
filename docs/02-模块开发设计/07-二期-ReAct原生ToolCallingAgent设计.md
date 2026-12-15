# 二期 Extension-1 模块开发设计文档：ReAct 原生 Tool Calling Agent

> **状态**：已完成并验证（72 项单测通过 / `ruff` & `pyrefly` 零错误 / `vue-tsc -b && vite build` 通过）  
> **所属阶段**：二期 Extension-1（基于 Phase 0–5 基线）  
> **遵循规范**：`docs/02-模块开发设计/06-二期扩展接入规范.md`（第二章红线约束 & 第三章 ReAct 原生 Tool Calling Agent）  
> **涉及核心路径**：`backend/app/core/ports.py`、`backend/app/config.py`、`backend/app/services/qa/llm_adapter.py`、`backend/app/services/agent/`（`__init__.py`、`models.py`、`tools.py`、`sandbox.py`、`runner.py`）、`backend/app/api/chat.py`、`frontend/src/types/api.ts`、`frontend/src/api/chat/streame.ts`、`frontend/src/views/chat/`、`frontend/src/components/ChatReferencesDrawer.vue`、`frontend/src/components/Input-field.vue`、`frontend/src/views/creatChat/creatChat.vue`、`tests/`

---

## 1. 模块目标与职责

### 1.1 模块目标
在 Phase 0–5 已完成多知识库隔离入库、混合检索 + Rerank + GraphRAG 融合检索、`KnowledgeQAService` 真流式 `rag` 问答闭环以及全栈可观测性的基线上，正式落地 **Extension-1：基于原生 Tool Calling 的 ReAct Agent**，替换当前 `backend/app/api/chat.py` 中的 `if agent_mode != "rag":` 占位分支，打通“多步自主推理 → 限权知识库/图谱/邻接切片工具调用 → 引用与三元组累积溯源 → 流式回答与 `ChatMessage` 持久化 → 前端时间线与引用抽屉渲染”的全链路闭环，同时保持现有 `rag` 主链路零回归。

### 1.2 核心职责
1. **扩展原生 Tool Calling 端口与适配器（`ports.py` & `llm_adapter.py`）**：
   - 在 `backend/app/core/ports.py` 中，于现有 `LLMProvider` 之外新增 `ToolCallingLLMProvider(Protocol)` 与标准契约 `ToolDefinition`、`ToolCallRequest`、`ToolAwareResponse`，不破坏 `KnowledgeQAService` 的精简 `LLMProvider` 契约；
   - 在 `backend/app/services/qa/llm_adapter.py` 中基于 LangChain `bind_tools` 与结构化 `AIMessage.tool_calls` / `ToolMessage` 实现原生适配器（不再恢复手写 JSON/正则提示词循环），提供测试替身 `CallableToolCallingLLMProvider`，并复用 `LLM_CALLS_TOTAL` / `LLM_CALL_DURATION` Prometheus 埋点。
2. **构建只读优先、严格限权的工具集（`backend/app/services/agent/tools.py` & `sandbox.py`）**：
   - 所有工具在实例化时通过工厂绑定已鉴权的 `authorized_kb_ids` 与数据库 `session`，工具参数 Schema 严禁暴露 `knowledge_base_id` / `tenant_id`，杜绝模型越权指定未授权知识库或跨租户查询；
   - 核心只读知识库工具：`kb_hybrid_search`（复用 `HybridGraphRetriever` 及无向量库时的 SQL 兜底）、`kb_graph_explore`（复用 `MySQLGraphStore.search_subgraph`，仅限会话内开启图谱的 KB）、`kb_source_neighbor_chunks`（校验来源归属授权 KB 且 `KnowledgeSource.status == "ready"`）；
   - 可选外部工具：`web_search`（受 `settings.web_search_enabled`、SSRF 防护、域名/频控保护）与 `python_sandbox`（受 `settings.sandbox_enabled` 控制，仅运行在隔离只读无网 Docker 容器中，严禁宿主机 `exec`）。
3. **实现 ReAct 执行引擎与步数熔断（`backend/app/services/agent/runner.py`）**：
   - 实现 `ReActAgentRunner`，维护单轮证据累积器 `EvidenceCollector`（去重 `CitationItem` 与 `graph_triples`），执行多步工具调用循环；
   - 严格受 `settings.agent_max_steps`（默认 `8`）约束，达到上限时强制收敛已有证据输出回答；任何工具异常或模型格式错误均受控降级，绝不崩溃或泄露堆栈。
4. **打通 SSE 事件协议、持久化与前端交互闭环**：
   - 替换 `backend/app/api/chat.py` 中的 `UNSUPPORTED_MODE` 占位逻辑，按 `thinking` → `tool_call` → `tool_result` → `citation` → `token` → `done` 协议流式输出，并将 `thinking_trace`、`tool_calls`、`citations`、`graph_triples` 持久化至 `ChatMessage`；
   - 核查并完善前端 `streame.ts`、`chat/index.vue`、`AgentStreamDisplay.vue`、`ChatReferencesDrawer.vue`、`Input-field.vue`、`creatChat.vue` 的展示与创建 `react` 会话交互闭环。

---

## 2. 功能需求及边界

### 2.1 本阶段包含（In Scope）
- **端口与 LLM 适配器扩展**：
  - `backend/app/core/ports.py` 新增 `ToolDefinition`、`ToolCallRequest`、`ToolAwareResponse`、`ToolCallingLLMProvider`；
  - `backend/app/services/qa/llm_adapter.py` 扩展 `_to_langchain_messages` 以支持 `assistant(tool_calls)` 与 `tool(tool_call_id, name, content)` 消息，在 `LangChainLLMProvider` 实现 `invoke_with_tools(...)`（或独立兼容适配器同时满足 `LLMProvider` 与 `ToolCallingLLMProvider`），并新增 `CallableToolCallingLLMProvider`。
- **ReAct Agent 模块（`backend/app/services/agent/`）**：
  - `models.py`：`AgentRunResult`、`EvidenceCollector`（跨工具去重累积 `CitationItem` 与 `graph_triples`，统一分配引用序号 `#1, #2...`）；
  - `tools.py`：`AgentTool` 封装与 `build_agent_tools(...)` 工厂，实现 `kb_hybrid_search`、`kb_graph_explore`、`kb_source_neighbor_chunks` 及按开关注册的 `web_search`、`python_sandbox`；
  - `sandbox.py`：隔离 Docker `python_sandbox` 执行器（`--network=none`、`--read-only`、`--cap-drop=ALL`、资源配额与超时截断）；
  - `runner.py`：`ReActAgentRunner`，执行原生 Tool Calling 循环、思维链提取（`reasoning_content` / `<think>` 剥离 / 伴随工具调用文本）、步数熔断收敛与异常降级。
- **配置与 API 接线**：
  - `backend/app/config.py`：在已有 `agent_max_steps` / `web_search_*` / `sandbox_*` 基础上补充可选安全防护开关（如 `web_search_allowed_domains`、`web_search_timeout_sec`、`web_search_max_calls_per_turn`），全部保留安全默认值（默认关闭外部工具）；
  - `backend/app/api/chat.py`：新增 `get_tool_calling_llm` / `get_agent_runner` 依赖注入（支持单测覆写），在 `send_message_sse` 中按 `agent_mode == "react"` 分发至 `ReActAgentRunner.stream_answer(...)`，保持 `rag` 分支逻辑 100% 不变。
- **前端展示与模式切换闭环**：
  - `frontend/src/types/api.ts` & `frontend/src/api/chat/streame.ts`：`ChatToolCall` 与 `onToolResult` 兼容可选 `call_id`；
  - `frontend/src/views/chat/index.vue`：修复同一步骤多次调用同一工具时 `onToolResult` 匹配冲突与重复 `citation` 防御去重；
  - `frontend/src/views/chat/components/AgentStreamDisplay.vue` & `frontend/src/components/ChatReferencesDrawer.vue`：完善工具执行中状态指示与 `neighbor` 邻接渠道中文标签映射；
  - `frontend/src/components/Input-field.vue` & `frontend/src/views/creatChat/creatChat.vue`：使创建新对话页支持切换 `RAG + Graph` / `ReAct Agent` 模式并动态展示当前会话模式标签。
- **测试与门禁**：
  - 新增 `tests/test_agent_tools_and_runner.py` 与 `tests/test_chat_react_api_e2e.py`，同步更新 `tests/test_chat_and_search_api.py` 与 `tests/test_system_acceptance.py` 中原 `UNSUPPORTED_MODE` 占位测试；
  - 达到全量质量门禁（`pytest --cov >= 80%`、`ruff check .` 零错误、`pyrefly check` 零错误、`vue-tsc -b && vite build` 通过）。

### 2.2 本阶段边界（Out of Scope）
- **不做数据库 Schema 迁移**：复用 Phase 0/4 已建成的 `chat_session.agent_mode`、`chat_message.thinking_trace`、`chat_message.tool_calls`、`chat_message.citations`、`chat_message.graph_triples`，不新增表或修改列。
- **不引入 LangGraph 重量级持久化 Checkpointer / 状态图框架**：当前单轮 ReAct 循环由精简可控的 `ReActAgentRunner` 实现，减少额外运行时依赖；接口契约保持纯净，未来如需升级 LangGraph 可平滑替换内部执行器。
- **不实现写操作工具或人类审批流（HITL）**：本阶段 Agent 工具严格坚持**只读优先**，不开放修改/删除知识库、上传文件或写数据库工具。
- **不实现 Auto-Wiki（Extension-2）与外部 Connectors/MCP/Channels（Extension-3）**。

---

## 3. 整体实现思路

1. **为什么必须在 `ports.py` 新增 `ToolCallingLLMProvider`，而不是修改现有 `LLMProvider`？**
   - 现有 `LLMProvider` 仅要求 `generate(messages)` 和 `stream(messages)`，被 `KnowledgeQAService`、`query_gate`、`HybridGraphRetriever` 及其全部 Phase 3–5 测试依赖（包括轻量函数适配器 `CallableLLMProvider`）。如果强行给 `LLMProvider` 增加 `invoke_with_tools` 必需方法，会破坏现有协议最小性并导致大量测试替身不兼容。
   - 因此选择**接口隔离原则（ISP）**：在 `ports.py` 新增独立的 `ToolCallingLLMProvider(Protocol)`，定义纯 Python 协议 `invoke_with_tools(messages, tools, *, tool_choice=None) -> ToolAwareResponse`。而生产适配器 `LangChainLLMProvider` **同时实现 `LLMProvider` 与 `ToolCallingLLMProvider`**：既能在循环中使用 `bind_tools` 进行结构化工具调用，又能在步数熔断的最终收敛步直接调用 `stream(...)` 实现真流式推送，同时与仅实现 `ToolCallingLLMProvider` 的最小测试 Mock 完全兼容。

2. **为什么严格禁止恢复手写 JSON/正则循环，而采用 LangChain `bind_tools` 原生 Tool Calling？**
   - 历史 `e83bbe3^` 版本的 `react_loop.py` 依赖提示词约束模型输出裸 JSON `{"tool": "...", "args": {...}}` 再用正则提取。该方案在真实模型上极易出现格式漂移（如输出半截代码块、嵌套说明文字导致 `json.loads` 失败）、无法处理单轮多工具并行调用、且在参数含复杂换行或代码片段时极易报错中断。
   - 采用 LangChain `BaseChatModel.bind_tools(open_ai_schemas)` 与原生 `AIMessage.tool_calls` / `ToolMessage(tool_call_id=...)` 后：
     1. 工具 Schema 与参数解析由模型原生 Function Calling 协议与 SDK 负责，结构化命中率与多工具并行调用能力显著提升；
     2. 每条工具返回通过标准 `tool_call_id` 与调用请求精确关联，符合 DeepSeek / OpenAI 多轮对话协议；
     3. 当模型返回异常格式时，LangChain 会将其捕获到 `AIMessage.invalid_tool_calls` 而非直接抛崩溃异常，Runner 可据此触发受控纠偏或降级总结。

3. **为什么工具必须“实例化时绑定权限”，且严禁在参数中暴露 `knowledge_base_id`？**
   - 如果把 `knowledge_base_id` 作为工具参数暴露给大模型，即使接口层做了会话初始化校验，LLM 仍可能因 Prompt 注入或幻觉传入其他租户/知识库的 UUID（IDOR 风险）。
   - 因此采用**构造期能力封装（Capability-based Security）**：`build_agent_tools(...)` 在接口完成 `_authorize_kbs(session, current_user, kb_ids)` 后，将 `authorized_kb_ids` 与 `session` 封闭绑定在工具闭包内；工具入参仅接收业务查询字段（`query`、`entity_or_query`、`source_id`、`sequence` 等），所有 SQL、Milvus 与图谱查询均强制施加 `knowledge_base_id.in_(authorized_kb_ids)` 与 `KnowledgeSource.status == "ready"` 过滤。

4. **为什么 `kb_source_neighbor_chunks` 需要跳过 `chunk_role == "parent"` 且按相对位置分页查询？**
   - 经核查 `backend/app/services/ingestion/pipeline.py`，入库切片时父块与子块共享同一 `KnowledgeChunk.sequence` 自增序列（如 `Parent0=0, Child0.0=1, Child0.1=2, Parent1=3, Child1.0=4`）。
   - 如果按 `sequence BETWEEN target - window AND target + window` 简单范围查询，一旦窗口跨越父块边界，就会把长达 1200 字的 `parent` 块与已包含在内的 `child` 块同时查出，造成严重的内容重复并浪费模型上下文。
   - 正确做法是过滤 `or_(KnowledgeChunk.chunk_role.is_(None), KnowledgeChunk.chunk_role != "parent")`，以 `sequence < target`（倒序取 `window` 条再反转）与 `sequence >= target`（正序取 `window + 1` 条）组合，精准给出连续的相邻叶子切片阅读窗口；若传入的 `sequence` 恰好指向父块，也能自然顺接返回其后续子块而不丢失上下文。

5. **为什么 `thinking` 事件需按“推理步骤/段落”推送，且前端 `onToolResult` 需引入 `call_id`？**
   - 经核查 `frontend/src/views/chat/index.vue` 第 94–97 行，`onThinking` 使用换行符拼接每次收到的 `delta`（`prev ? `${prev}\n${delta}` : delta`）。因此后端在每个 ReAct step 完成后将本步提取的推理文本作为一个完整的 step `thinking` 事件推送（`{"step": step, "delta": thought}`），既能保持实时进度反馈，又能与 `done.thinking_trace`（`\n` 拼接）及刷新历史消息完全一致。
   - 经核查 `chat/index.vue` 第 105 行，现有 `onToolResult` 仅按 `step` 与 `tool` 名称查找目标条目；当原生 Tool Calling 在同一步骤内并行发起两次同类工具调用（如两次不同 query 的 `kb_hybrid_search`）时，仅靠 `(step, tool)` 会把第二个结果覆盖到第一条卡片上。在 `tool_call` / `tool_result` 事件中携带 `call_id`（并在前端优先按 `call_id` 匹配、兼容回退未填充 `output` 的匹配项），即可彻底解决并行调用回填错位问题。

---

## 4. 核心执行流程

### 4.1 ReAct Agent 端到端交互时序（`POST /api/chat/sessions/{id}/messages`, `agent_mode="react"`）

```mermaid
sequenceDiagram
    participant U as "前端 (chat/index.vue)"
    participant API as "FastAPI (/api/chat)"
    participant DB as "MySQL (Session/Message)"
    participant Runner as "ReActAgentRunner"
    participant LLM as "ToolCallingLLMProvider"
    participant Tools as "Authorized Tools (Hybrid/Graph/Neighbor)"

    U->>API: "POST /sessions/{id}/messages {content}"
    API->>DB: "校验会话归属 + _authorize_kbs 二次鉴权 + 落库 UserMessage"
    API-->>U: "200 text/event-stream"

    API->>Runner: "stream_answer(query, authorized_kb_ids, history)"
    loop "step = 1 .. max_steps (受 settings.agent_max_steps 约束)"
        Runner->>LLM: "invoke_with_tools(messages, tool_defs)"
        LLM-->>Runner: "ToolAwareResponse (content, reasoning_content, tool_calls)"
        opt "存在推理文本或伴随思考"
            Runner-->>API: "event: thinking {step, delta}"
            API-->>U: "SSE thinking"
        end
        alt "模型决定不再调用工具 (tool_calls 为空)"
            Runner-->>API: "event: token {delta} (分段/流式输出)"
            API-->>U: "SSE token"
        else "模型请求调用 1..N 个原生工具"
            loop "每个 ToolCallRequest"
                Runner-->>API: "event: tool_call {step, call_id, tool, args}"
                API-->>U: "SSE tool_call"
                Runner->>Tools: "execute(args) [绑定 authorized_kb_ids]"
                Tools-->>Runner: "结构化结果 + 新增 citations + graph_triples"
                Runner-->>API: "event: tool_result {step, call_id, tool, output}"
                API-->>U: "SSE tool_result"
                opt "有新引用产生"
                    Runner-->>API: "event: citation {CitationItem}"
                    API-->>U: "SSE citation"
                end
            end
            Runner->>Runner: "追加 AssistantMessage(tool_calls) 与 ToolMessage"
        end
    end

    opt "达到步数上限仍未直接作答 -> 强制收敛"
        Runner->>LLM: "禁用工具 (tools=[]) 强制基于已有证据总结 (优先 stream)"
        LLM-->>Runner: "最终收敛正文流"
        Runner-->>API: "event: token {delta}"
        API-->>U: "SSE token"
    end

    Runner-->>API: "event: done {answer, status, thinking_trace, tool_calls, citations, graph_triples}"
    API->>DB: "持久化 AssistantMessage (含 4 项溯源列)"
    API-->>U: "SSE done"
```

### 4.2 步数熔断与异常受控降级流程（`ReActAgentRunner`）

```mermaid
flowchart TD
    Start["开始 ReAct 循环: step = 1"] --> CallLLM["调用 invoke_with_tools(messages, tools)"]
    CallLLM -->|"LLM 调用异常"| CheckEv{"是否已收集证据?"}
    CheckEv -- "是" --> DegEv["推送 error(GENERATION_FAILED)\n输出基于已收集证据的降级摘要\nstatus = retrieval_only"]
    CheckEv -- "否" --> DegFail["推送 error(GENERATION_FAILED)\n输出安全错误提示\nstatus = failed"]

    CallLLM -->|"正常返回"| HasInvalid{"存在 invalid_tool_calls\n且无有效 tool_calls?"}
    HasInvalid -- "是" --> CanRetry{"step < max_steps?"}
    CanRetry -- "是" --> RetryPrompt["追加格式纠偏提示进入下一步"] --> NextStep["step += 1"]
    CanRetry -- "否" --> ForceSynth["强制收敛步: tools=[] 禁用工具\n基于已有证据流式/同步生成最终回答"]

    HasInvalid -- "否" --> HasTools{"存在有效 tool_calls?"}
    HasTools -- "否 (直接作答)" --> EmitTokens["校验非空并推送 token 流\nstatus = generated"]
    HasTools -- "是" --> ExecTools["依次执行工具 (单工具异常捕获为 error 字段)\n推送 tool_call / tool_result / 新 citation"]
    ExecTools --> ReachCap{"是否已达到 max_steps?"}
    ReachCap -- "否" --> NextStep
    ReachCap -- "是" --> ForceSynth

    NextStep --> CallLLM
    ForceSynth --> SynthOK{"收敛生成成功?"}
    SynthOK -- "是" --> EmitSynth["推送收敛 token 流\nstatus = generated (meta.max_steps_reached=true)"]
    SynthOK -- "否" --> CheckEv
```

---

## 5. 数据结构与配置设计

> **说明**：本阶段 **不新增数据库表、不修改数据库列、不生成 Alembic 迁移**，完全复用 `backend/db/chat_models.py` 中已存在的 `ChatSession.agent_mode` 与 `ChatMessage`（`content`、`thinking_trace`、`tool_calls`、`citations`、`graph_triples`）列。

### 5.1 端口层数据契约（`backend/app/core/ports.py`）

| 结构名称 | 类型 / 字段 | 说明 |
| --- | --- | --- |
| `ToolDefinition` | `name: str`, `description: str`, `parameters_schema: dict[str, Any]` | 框架无关的工具描述契约，可无损映射为 OpenAI / LangChain Function Schema |
| `ToolCallRequest` | `id: str`, `name: str`, `args: dict[str, Any]` | 模型原生返回的结构化工具调用请求 |
| `ToolAwareResponse` | `content: str = ""`, `tool_calls: list[ToolCallRequest]`, `reasoning_content: str = ""`, `invalid_tool_calls: list[dict[str, Any]]` | 统一承载正文、推理链、原生工具调用请求与畸形调用诊断 |

### 5.2 工具内部输出与证据累积契约（`backend/app/services/agent/models.py`）

- `AgentToolResult`：
  - `public_output: dict[str, Any]`：推送给前端 `tool_result` SSE 与落库 `ChatMessage.tool_calls[*].output` 的精简结构化数据（如 `hit_count`、`hits` 摘要、`triple_count`、`chunk_count`、`error` 等，单条预览文本受截断保护以防 JSON 膨胀）；
  - `llm_observation: dict[str, Any]`：序列化入 `ToolMessage.content` 供模型下一步推理的结构化证据（包含足够完整的上下文内容与 `source_id`/`sequence`/`page`/`filename` 以便继续调用 `kb_source_neighbor_chunks` 或引用标注）；
  - `citations: list[CitationItem]`：本工具调用召回的可引用片段；
  - `graph_triples: list[dict[str, Any]]`：本工具调用召回的知识图谱三元组。
- `EvidenceCollector`：
  - 维护 `citations_by_chunk_id: dict[str, CitationItem]`（保留首次插入顺序，分配连续 `index = 1, 2, ...`）与 `triples_by_key: dict[tuple[str, str, str], dict[str, Any]]`；
  - 提供 `absorb(citations, graph_triples) -> list[CitationItem]`：合并多路渠道标记后，仅返回本次**新发现**的 `CitationItem` 列表供即时推送 `event: citation`。

### 5.3 SSE 事件协议与持久化字段对齐

| SSE `event` | `data` JSON 结构 | 落库字段 / 前端消费 |
| --- | --- | --- |
| `thinking` | `{"step": 1, "delta": "..."}` | 累积拼接为 `ChatMessage.thinking_trace`；前端 `AgentStreamDisplay.vue` 折叠面板实时展示 |
| `tool_call` | `{"step": 1, "call_id": "call_...", "tool": "kb_hybrid_search", "args": {...}}` | 记录到 `tool_calls` 列表；前端追加工具步骤时间线卡片 |
| `tool_result` | `{"step": 1, "call_id": "call_...", "tool": "kb_hybrid_search", "output": {"hit_count": 3, ...}}` | 回填到对应 `tool_calls[*].output` 并落库 `ChatMessage.tool_calls` |
| `citation` | `CitationItem.to_dict()`（含全局唯一 `index`、`chunk_id`、`source_id`、`filename`、`page`、`parent_content`、`retrieval_channels`） | 实时追加右侧 `ChatReferencesDrawer.vue` 依据列表 |
| `token` | `{"delta": "..."}` | 增量渲染助手 Markdown 正文 |
| `error` | `{"code": "GENERATION_FAILED" \| ..., "message": "..."}` | 仅在致命或降级中断时推送；单工具可控异常不中断 SSE，通过 `tool_result.output.error` 反馈 |
| `done` | `{"answer": "...", "status": "generated" \| "retrieval_only" \| "failed", "thinking_trace": "...", "tool_calls": [...], "citations": [...], "graph_triples": [...], "graph_summary": "...", "clarifications": [], "retrieval_meta": {"mode": "react", "steps": 2, "max_steps_reached": false, "tools_used": [...]}}` | 完整写入 `ChatMessage`（`content`、`thinking_trace`、`tool_calls`、`citations`、`graph_triples`） |

### 5.4 `Settings` 配置项复用与安全扩展（`backend/app/config.py`）

复用现有 `Settings` 配置项（均已有默认值，不破坏现有 `.env` 与测试）：
- `agent_max_steps: int = 8`（运行时安全限幅 `1..20`）
- `web_search_enabled: bool = False`
- `web_search_provider: str = "duckduckgo"`
- `web_search_api_key: str = ""`
- `sandbox_enabled: bool = False`
- `sandbox_docker_image: str = "python:3.11-slim"`
- `sandbox_timeout_sec: int = 15`

新增可选安全防护配置（均带安全默认值）：
- `web_search_allowed_domains: list[str] = []`（非空时仅放行白名单后缀域名；无论是否配置均强制拦截内网/回环/云元数据 IP）
- `web_search_timeout_sec: int = 8`
- `web_search_max_calls_per_turn: int = 3`

---

## 6. 核心类、函数及接口设计

### 6.1 端口协议扩展（`backend/app/core/ports.py`）

```python
@dataclass(frozen=True)
class ToolDefinition:
    """框架无关的工具 Schema 描述。"""
    name: str
    description: str
    parameters_schema: dict[str, Any]


@dataclass(frozen=True)
class ToolCallRequest:
    """大模型返回的结构化工具调用请求。"""
    id: str
    name: str
    args: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ToolAwareResponse:
    """支持原生 Tool Calling 与推理链提取的统一模型响应。"""
    content: str = ""
    tool_calls: list[ToolCallRequest] = field(default_factory=list)
    reasoning_content: str = ""
    invalid_tool_calls: list[dict[str, Any]] = field(default_factory=list)


class ToolCallingLLMProvider(Protocol):
    """支持原生 Function/Tool Calling 的大模型协议。"""

    def invoke_with_tools(
        self,
        messages: Sequence[Mapping[str, Any]],
        tools: Sequence[ToolDefinition],
        *,
        tool_choice: str | None = None,
    ) -> ToolAwareResponse: ...
```

### 6.2 LangChain 适配器与测试替身（`backend/app/services/qa/llm_adapter.py`）

- 升级 `_to_langchain_messages(messages: Sequence[Mapping[str, Any]]) -> list[BaseMessage]`：
  - 兼容原有 `system` / `user` / `assistant` 纯文本字典；
  - 新增支持 `assistant` 携带 `tool_calls` 转换为 `AIMessage(content=..., tool_calls=[{"id": ..., "name": ..., "args": ..., "type": "tool_call"}])`；
  - 新增支持 `role == "tool"` 转换为 `ToolMessage(content=..., tool_call_id=..., name=...)`。
- 为 `LangChainLLMProvider` 新增 `invoke_with_tools(...) -> ToolAwareResponse`（同时满足 `LLMProvider` 与 `ToolCallingLLMProvider`）：
  1. 将 `tools` 转换为 OpenAI Tool Schema 列表 `[{"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.parameters_schema}}]`；
  2. 当 `tools` 非空时调用 `self.model.bind_tools(schemas, **({"tool_choice": tool_choice} if tool_choice is not None else {}))`，为空时直接调用 `self.model`；
  3. 完整复用 `LLM_CALLS_TOTAL.labels(model=self._model_name, status=status).inc()` 与 `LLM_CALL_DURATION.labels(model=self._model_name).observe(duration)`；
  4. 提取推理链：优先读取 `resp.additional_kwargs.get("reasoning_content")` 与内容块中 `type in {"reasoning", "thinking"}`，再对 `content` 执行非工具性质的 `<think>...</think>` 展示提取，汇总为 `reasoning_content`；
  5. 读取 `resp.tool_calls` 构造 `list[ToolCallRequest]`，并将 `resp.invalid_tool_calls` 透传至 `ToolAwareResponse.invalid_tool_calls`。
- 新增 `CallableToolCallingLLMProvider`：
  - 接收 `fn: Callable[[list[dict[str, Any]], Sequence[ToolDefinition]], ToolAwareResponse]`，用于测试替身注入与依赖覆盖。

### 6.3 只读优先、严格限权工具集（`backend/app/services/agent/tools.py` & `sandbox.py`）

统一工具包装类 `AgentTool`：
- 属性：`definition: ToolDefinition`、`handler: Callable[[dict[str, Any]], AgentToolResult]`
- 参数校验：执行前基于工具声明或 Pydantic 模型校验参数类型、边界裁剪与必填字段，剔除未声明参数（防止模型注入 `knowledge_base_id` 等非法参数）。

工厂函数 `build_agent_tools(...) -> list[AgentTool]`：
- 签名：`build_agent_tools(*, session: Session, authorized_kb_ids: Sequence[str], settings: Settings, retriever: KnowledgeRetriever | None = None, graph_store: GraphStore | None = None, fallback_retrieve: Callable[[str, Sequence[str]], EvidenceBundle] | None = None, web_search_fn: Callable[..., list[dict[str, str]]] | None = None, sandbox_runner: Callable[..., Any] | None = None) -> list[AgentTool]`
- 工具明细：
  1. **`kb_hybrid_search(query: str, top_k: int = 5)`**：
     - 校验 `query.strip()` 非空、`top_k` 限幅 `1..10`；
     - 内部固定传入闭包绑定的 `authorized_kb_ids` 调用 `retriever.retrieve(query=..., knowledge_base_ids=authorized_kb_ids, options=RetrievalOptions(top_k=top_k))`（若未配置向量库则降级调用 `fallback_retrieve(query, authorized_kb_ids)`）；
     - 产出 `bundle.citations`（标注既有检索渠道）、`bundle.graph_triples` 与截断安全的命中摘要列表。
  2. **`kb_graph_explore(entity_or_query: str, hops: int = 2)`**：
     - 查询 `authorized_kb_ids` 中满足 `graph_enabled == True`（按 `kb.retrieval_config.get("graph_enabled", settings.kb_default_graph_enabled)` 判定）的知识库列表；若为空，直接返回无图谱可查提示；
     - 调用 `extract_query_entities(entity_or_query)` 构造检索词，对每个开启图谱的 KB 调用 `graph_store.search_subgraph(..., hops=clamp(hops, 1, 3), limit=20, max_relations=50, max_source_chunks=10)`；
     - 对返回的 `chunk_ids` / `source_chunks` 在 SQL 中二次校验 `KnowledgeSource.knowledge_base_id.in_(graph_kb_ids)` 且 `KnowledgeSource.status == "ready"`（并可按 `expand_parents` 回填 `parent_content`），构造带 `retrieval_channels=["graph"]` 的 `CitationItem` 与 `triples`。
  3. **`kb_source_neighbor_chunks(source_id: str, sequence: int, window: int = 2)`**：
     - 校验 `sequence >= 0`，`window` 限幅 `1..5`；
     - 强制查询 `KnowledgeSource.id == source_id`、`KnowledgeSource.knowledge_base_id.in_(authorized_kb_ids)`、`KnowledgeSource.status == "ready"`；不满足时返回统一受控拒绝信息，不泄露来源存在性；
     - 跳过 `chunk_role == "parent"`，在当前 `source_id` 下分别拉取 `sequence < target` 的前 `window` 条与 `sequence >= target` 的后 `window + 1` 条切片，按 `sequence` 升序返回并附带 `retrieval_channels=["neighbor"]` 引用记录。
  4. **`web_search(query: str, max_results: int = 5)`**（仅当 `settings.web_search_enabled=True` 注册）：
     - 单轮调用次数受 `settings.web_search_max_calls_per_turn` 限制；
     - 执行 URL/IP SSRF 防护（拒绝内网、回环、链路本地与保留地址）、可选域名白名单过滤及 HTTP 超时控制；返回结果包装不可信外部文本提示，不混入 KB `CitationItem`。
  5. **`python_sandbox(code: str)`**（仅当 `settings.sandbox_enabled=True` 注册）：
     - 调用 `sandbox.py::run_python_sandbox`，在隔离 Docker 容器（`--network=none --memory=512m --cpus=1 --pids-limit=64 --read-only --cap-drop=ALL --security-opt=no-new-privileges`）中以 `python -I /workspace/main.py` 执行，严格受 `settings.sandbox_timeout_sec` 与 `stdout/stderr` 字符上限控制，禁止宿主机 `exec`。

### 6.4 ReAct 执行引擎（`backend/app/services/agent/runner.py`）

```python
class ReActAgentRunner:
    def __init__(
        self,
        *,
        llm: ToolCallingLLMProvider,
        tools: Sequence[AgentTool],
        authorized_kb_ids: Sequence[str],
        settings: Settings | None = None,
        token_chunk_size: int = 32,
    ) -> None: ...

    def stream_answer(
        self,
        *,
        query: str,
        history: Sequence[Mapping[str, str]] = (),
        max_steps: int | None = None,
    ) -> Iterator[dict[str, Any]]: ...
```

核心逻辑：
1. 构建 System Prompt（包含 `settings.qa_assistant_role`、引用标注规范 `【文件名 · 第M页】`、只读工具使用原则、反 Prompt 注入约束及当前关联 KB 状态提示）+ 最近 10 条 `history` + 当前 `query`。
2. 迭代执行原生 Tool Calling（步数严格受 `max_steps` 约束），每步提取 `thinking`、`tool_call`、`tool_result`、去重并递增编号推送 `citation`。
3. 达到步数上限时执行强制收敛：移除工具定义（`tools=[]`）并注入收敛总结提示词；若 `self.llm` 同时实现了 `LLMProvider.stream(...)` 则直接真流式逐 Token 推送 `token`；若模型或测试替身仍异常返回工具调用且无文本，则从 `EvidenceCollector` 确定性拼装结构化证据摘要兜底，保证必定在有限步数内收敛结束。
4. 返回 `done` 事件汇总 `answer`、`status`、`thinking_trace`、`tool_calls`、`citations`、`graph_triples`、`graph_summary`、`clarifications=[]`、`retrieval_meta`。

### 6.5 API 路由与依赖注入升级（`backend/app/api/chat.py`）

- 新增可覆写依赖：
  - `get_tool_calling_llm(request: Request, settings: Settings = Depends(get_settings)) -> ToolCallingLLMProvider`：默认返回 `LangChainLLMProvider(create_model(settings=settings))`；
  - `build_chat_retriever(session: Session, settings: Settings) -> KnowledgeRetriever | None`：抽离共享装配逻辑供 `get_qa_service` 与 `ReActAgentRunner` 复用；
  - `get_agent_runner(request: Request, session: Session = Depends(get_db), settings: Settings = Depends(get_settings)) -> Callable[[Sequence[str]], ReActAgentRunner]`（或按会话 `kb_ids` 现场构造工具绑定的工厂依赖，确保工具在每次请求中**显式绑定当前已二次鉴权的 `kb_ids` 与 `session`**！）。
- 在 `send_message_sse` 中：
  - 先对 `chat_sess.knowledge_base_ids` 执行 `_authorize_kbs(session, current_user, ...)`；
  - `if agent_mode == "react":` 迭代 `agent_runner.stream_answer(...)` 输出 SSE，并在流完成后将 `final_done` 中的 `content`、`thinking_trace`、`tool_calls`、`citations`、`graph_triples` 持久化到 `ChatMessage`；
  - `else`（`agent_mode == "rag"`）：完全保持原有 `qa_service.stream_answer(...)` 路径不变。

### 6.6 前端全链路核查与同步完善

1. `frontend/src/types/api.ts` & `frontend/src/api/chat/streame.ts`：
   - 为 `ChatToolCall` 与 `onToolResult` 载荷补齐可选 `call_id?: string` 字段。
2. `frontend/src/views/chat/index.vue`：
   - `onToolResult` 优先按 `call_id` 精准匹配，回退 `(step, tool, output === undefined)`；
   - `onCitation` 增加按 `chunk_id` 去重保护，与后端保持幂等；
   - `EmptyState` 根据 `mode` 展示对应能力引导语。
3. `frontend/src/views/chat/components/AgentStreamDisplay.vue` & `frontend/src/components/ChatReferencesDrawer.vue`：
   - `AgentStreamDisplay.vue` 在工具尚未返回 `output` 时展示“执行中…”状态提示；
   - `ChatReferencesDrawer.vue` 在 `CHANNEL_LABEL` 补充 `neighbor: "邻接"`，确保三类 KB 工具来源均能清晰展示中文渠道标签。
4. `frontend/src/components/Input-field.vue` & `frontend/src/views/creatChat/creatChat.vue`：
   - 修复当前 `Input-field.vue` 硬编码“RAG + Graph 融合问答”标签并忽略 `mode` prop 的问题；
   - 在 `creatChat.vue` 开启 `:allow-mode-switch="true"`，复用已在 `vite.config.ts` 注册的 `RadioGroup` / `RadioButton` 提供 `RAG + Graph` 与 `ReAct Agent` 切换。

---

## 7. 与其他模块的交互方式

1. **与鉴权与知识库 RBAC（`security.py` & `knowledge_models.py`）**：
   - `chat.py` 在创建会话（`POST /sessions`）、修改关联知识库（`PATCH /sessions/{id}`）及每次发送消息前（`POST /sessions/{id}/messages`）均执行 `_authorize_kbs`，拦截跨租户及被移除成员；
   - ReAct 工具仅接收已经过二次鉴权的 `authorized_kb_ids`，并在 `kb_source_neighbor_chunks` 与 `kb_graph_explore` 中进一步校验 `KnowledgeSource.status == "ready"`。
2. **与 Phase 3/4 检索与图谱层（`HybridGraphRetriever` & `MySQLGraphStore`）**：
   - `kb_hybrid_search` 直接复用 `HybridGraphRetriever` 及其 Milvus `(knowledge_base_id, embedding_model_id, generation)` 三重隔离、Rerank 与双轨预算产出 `EvidenceBundle`；在未配置向量库的离线/轻量环境中安全降级复用 `_fallback_literal_bundle`；
   - `kb_graph_explore` 复用 `MySQLGraphStore.search_subgraph` 与 `extract_query_entities`，遵守图谱预算截断及 KB `graph_enabled` 配置隔离。
3. **与可观测性模块（`backend/app/core/observability.py`）**：
   - `LangChainLLMProvider.invoke_with_tools` 的每次模型推理与收敛调用均自动记录 `LLM_CALLS_TOTAL` 与 `LLM_CALL_DURATION`，可在 `/metrics` 统一观测；不记录敏感 API Key 或原始文档隐私片段。

---

## 8. 异常处理与边界情况

| 异常场景 | 处理策略 |
| --- | --- |
| 模型在原生 Tool Calling 中传回未知工具名或越权参数（如尝试注入 `knowledge_base_id`） | 工具白名单查找失败返回 `{"error": "工具不可用或未启用"}`；参数校验阶段剥离未声明参数，绝不执行未授权操作 |
| 工具内部发生数据库、向量库或外部请求异常 | 在 `ReActAgentRunner` 单次工具调用边界捕获异常，记录安全警告日志（不含敏感凭据与完整堆栈），将结构化 `{"error": "..."}` 作为 `tool_result` 返回模型自主降级 |
| `kb_source_neighbor_chunks` 请求不存在、未就绪（`parsing`/`failed`/`deleted`）或非授权 KB 的 `source_id` | 返回统一脱敏错误 `{"error": "未找到可访问的就绪文档来源", "chunks": []}`，防止跨租户来源 ID 探测 |
| `kb_graph_explore` 时会话内所有 KB 均未开启图谱 | 直接返回空三元组与明确提示，不扫描禁用图谱 KB 的图谱表 |
| 模型返回格式畸形的 `invalid_tool_calls` | 在未达步数上限时向对话追加纠偏反馈重试；达到上限则进入无工具强制收敛分支 |
| 循环达到 `settings.agent_max_steps` 仍未直接输出回答 | 禁用工具调用并注入收敛指令总结已有证据；若模型仍拒绝给出文本，由 `EvidenceCollector` 确定性生成证据摘要兜底 |
| LLM API 限流、超时或连接中断 | 若已有工具收集的证据，推送 `error(GENERATION_FAILED)` 并以 `status="retrieval_only"` 返回已搜集引用与摘要；若无证据则返回 `status="failed"`，确保会话消息状态一致 |
| 会话 `knowledge_base_ids` 为空 | KB 工具返回空提示引导先关联知识库，不触发无效 Embedding/Milvus 调用；若启用了 `web_search`/`python_sandbox` 仍可受控使用 |
| `web_search` 遇到内网/元数据 URL 或域名不在白名单 | SSRF 校验直接拦截并返回受控错误，严禁请求内网服务 |
| `python_sandbox` Docker 未安装、超时或输出超长 | 捕获 `FileNotFoundError` / `TimeoutExpired`，返回结构化错误或超时标记，对 `stdout/stderr` 执行截断保护 |
| 客户端在 SSE 流中途主动 `Abort` | 生成器 `GeneratorExit` 及时中止，不向数据库写入残缺助手消息 |

---

## 9. 测试方案及验收标准

### 9.1 自动化测试清单（Zero-network，全离线可运行）

1. **`tests/test_agent_tools_and_runner.py`（新增）**：
   - **端口与适配器契约**：验证 `ToolCallingLLMProvider` 协议、`_to_langchain_messages` 多角色与 `ToolMessage` 转换、`LangChainLLMProvider.invoke_with_tools` 的 `bind_tools` / `reasoning_content` / `<think>` / `invalid_tool_calls` 提取及 Prometheus `LLM_CALLS_TOTAL` / `LLM_CALL_DURATION` 计数；
   - **工具权限隔离与安全红线**：
     - 验证 `kb_hybrid_search` 参数中不存在 `knowledge_base_id`、且即使模型伪造传参也绝不会查出未授权 KB 或 `status != "ready"` 的切片；
     - 验证 `kb_graph_explore` 跳过未开启 `graph_enabled` 的 KB，仅检索已开启 KB 的就绪子图；
     - 验证 `kb_source_neighbor_chunks` 跳过 `parent` 切片按连续叶子切片窗口返回、且跨库/未就绪 `source_id` 被统一拒绝；
     - 验证 `web_search` 默认未注册，开启后受域名白名单、SSRF 内网拦截与单轮频控保护（使用注入假搜索函数，零外网）；
     - 验证 `python_sandbox` 默认未注册，开启后使用注入假 `subprocess.run` 校验 Docker `--network=none`、`--read-only`、`--memory`、`--cap-drop=ALL` 参数及超时处理；
   - **ReAct 引擎与步数熔断**：
     - 验证多步工具调用循环（`kb_hybrid_search` → `kb_source_neighbor_chunks` / `kb_graph_explore` → 最终回答）的精确 SSE 事件顺序与 `EvidenceCollector` 引用去重编号；
     - 验证无限调用工具的 Mock 模型在达到 `agent_max_steps` 时强制禁用工具收敛总结；
     - 验证单工具异常与 LLM 异常的受控降级，以及 `invalid_tool_calls` 纠偏。
2. **`tests/test_chat_react_api_e2e.py`（新增）**：
   - 通过 `FastAPI TestClient` + 内存 SQLite + `dependency_overrides[get_tool_calling_llm]` 跑通完整 ReAct API 端到端链路：
     - 创建多知识库（一个开启图谱、一个未开启图谱，另建一个未授权跨租户 KB）并注入就绪父子切片与图谱证据；
     - 创建 `agent_mode="react"` 会话，发送消息触发多步工具调用；
     - 解析 SSE 事件流验证 `thinking` / `tool_call` / `tool_result` / `citation` / `token` / `done` 完整字段与顺序；
     - 查询 `GET /api/chat/sessions/{id}/messages` 验证 `ChatMessage` 持久化的 `thinking_trace`、`tool_calls`、`citations`、`graph_triples`；
     - 验证会话成员被移出 KB 后再发消息返回 `403`，且现有 `agent_mode="rag"` 主链路零回归。
3. **已有边界测试适配**：
   - 更新 `tests/test_chat_and_search_api.py`（原 `test_chat_react_mode_returns_controlled_notice_and_legacy_override_still_works`）与 `tests/test_system_acceptance.py`（原 `test_react_mode_extension_boundary_contract`），从验证 `UNSUPPORTED_MODE` 占位升级为验证 ReAct 原生工具调用闭环及错误降级边界，同时保留 `get_chat_model_fn` 兼容性验证。

### 9.2 全栈质量门禁
- `pytest --cov --cov-report=term-missing`：全部用例通过且总覆盖率 `>= 80%`；
- `ruff check .`：零错误；
- `pyrefly check`：零错误；
- `cd frontend && npm run build`（`vue-tsc -b && vite build`）：类型检查与打包构建零错误通过。

---

## 10. 后续扩展方向

1. **Extension-2（Auto-Wiki 知识维基引擎）**：在已就绪的 `KnowledgeChunk` 与 `KgEntity`/`KgRelation` 之上异步生成 Wiki 词条，未来可为 ReAct Agent 新增只读工具 `kb_wiki_lookup` 直接检索结构化概念页面。
2. **Extension-3（外部 Connectors / MCP Server / Channels）**：复用 `KnowledgeSource` 的 `connector_id` / `external_id` 与统一入库管道；MCP Server 可直接复用 `services/agent/tools.py` 中的只读限权检索工具定义对外暴露标准工具能力。
3. **真流式工具决策与可观测追踪（OpenTelemetry Span）**：在确认模型首包无 `tool_call_chunks` 后进一步支持单次直答的真流式首字推送，并为每个 ReAct step 与工具调用绑定细粒度 OpenTelemetry Span 耗时追踪。
