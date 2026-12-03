# WeKnora 全量 Python 复刻开发文档

> 本文档基于当前 `langchainRag` 仓库的实际代码进度编写，目标是在**保留现有 Python 技术栈（FastAPI + SQLAlchemy 2.x + Celery/Redis + Milvus 2.5+ + LangChain）与 Vue 3 前端**的前提下，完整复刻 [Tencent/WeKnora](https://github.com/Tencent/WeKnora) 的核心架构与全量能力。

---

## 1. 现状盘点与差距分析（Gap Analysis）

### 1.1 当前 `langchainRag` 已具备的基础

1. **Web 与基础设施**（[factory.py](file:///backend/app/factory.py)、[config.py](file:///backend/app/config.py)、[celery_app.py](file:///backend/app/core/celery_app.py)）
   - FastAPI 应用工厂、JWT（`user_id` 作为 `sub`）+ RBAC（`admin` / `uploader` / `viewer`）、SlowAPI 限流、Prometheus `/metrics`、`/health`、RequestID 与 JSON 日志、优雅停机。
   - Celery + Redis 异步任务队列（`acks_late=True`、`worker_prefetch_multiplier=1`）及 MySQL `GET_LOCK` 连接级互斥锁。
2. **主 RAG 链路**（[models.py](file:///backend/db/models.py)、[processor.py](file:///backend/app/services/processor.py)、[retrieval_service.py](file:///backend/app/services/retrieval_service.py)、[qa_service.py](file:///backend/app/services/qa_service.py)）
   - `TechnicalDocument` + `DocumentChunk`（父子两级切片、结构化切片 v1/v2、页码/bbox/关系元数据）。
   - 子块双路召回（Dense `bge-m3` + Milvus BM25 Sparse）→ 客户端 RRF 融合 → 父块展开 → 预算贪心合并 → `query_expansion` / `multi_query` / `query_gate`。
   - 独立高精 PDF 解析子包 [backend/pdfchain/](file:///backend/pdfchain/README.md) 与 WeKnora `docreader` gRPC 客户端原型（[weknora_grpc.py](file:///backend/app/services/weknora_grpc.py)、[weknora_reader.py](file:///backend/app/services/weknora_reader.py)、[parse_artifacts.py](file:///backend/app/services/parse_artifacts.py)、[parse_vision.py](file:///backend/app/services/parse_vision.py)）。
3. **隔离知识库与 Wiki 原型**（[knowledge_models.py](file:///backend/db/knowledge_models.py)、[wiki_models.py](file:///backend/db/wiki_models.py)）
   - `KnowledgeBase` / `KnowledgeSource` / `KnowledgeChunk` 与 `WikiPage` / `WikiRevision` 表及 Alembic 迁移。
   - 隔离 Milvus 原型（[isolated_milvus.py](file:///backend/app/services/isolated_milvus.py)）、Wiki 证据校验（[wiki_evidence.py](file:///backend/app/services/wiki_evidence.py)）、草稿生成（[wiki_generate.py](file:///backend/app/services/wiki_generate.py)）及版本条件更新（[wiki_store.py](file:///backend/app/services/wiki_store.py)）。
4. **前端基础**（[registry.ts](file:///frontend/src/modules/registry.ts)、[router/index.ts](file:///frontend/src/router/index.ts)）
   - Vue 3 + TypeScript + Pinia + Vue Router 模块化架构（`documents`、`chunks`、`ask`、`auth`、`knowledge`）。

### 1.2 与 Tencent/WeKnora 的核心差距

| 能力域 | WeKnora 目标能力 | 当前 `langchainRag` 状态 | 复刻策略 |
| --- | --- | --- | --- |
| **多租户与知识库一等公民** | 租户隔离 + KB 级配置（模型/切片/检索策略/权限） | `TechnicalDocument` 无 KB 归属；`KnowledgeBase` 仅 admin 原型 | **双轨收敛**：将 KB 升级为一等公民，统一数据模型与隔离策略 |
| **多模态文档解析** | 10+ 格式（PDF/Word/Excel/XMind/图片OCR/音视频）+ docreader | 已有 `docreader` gRPC 客户端原型与 `parse_vision` | 正式接入 `docreader` + Python 解析器兜底 + 多模态 VLM 异步管线 |
| **高级检索与 GraphRAG** | Dense + BM25 + GraphRAG + CrossEncoder/MMR 重排 | 有 Dense + BM25 + RRF + 块间关系一跳扩展 | 补齐 Rerank/MMR、实体关系抽取与知识图谱检索（NetworkX/Neo4j） |
| **ReAct 自主推理 Agent** | 任务拆解、多轮检索、Thinking 模式、工具调用、沙箱、MCP | 仅单轮 RAG（`qa_service.py`） | 基于 `LangGraph` 构建状态机 Agent + 沙箱执行器 + MCP Server/Client |
| **自维护 Wiki 模式** | 文档→实体/摘要→跨文档聚合→图谱→版本/审核/自动增量更新 | 已有 `WikiPage`/`WikiRevision` 与手动草稿生成原型 | 补齐发布状态机、Diff/回滚、知识图谱可视化、文档变更联动更新 |
| **外部数据源自动同步** | 飞书/Notion/Confluence/语雀/GitHub/RSS/本地目录定时同步 | 无 | 新增 Connector 抽象 + Celery Beat 定时增量同步 |
| **多渠道集成与可观测** | 企业微信/飞书/Slack/Telegram/Web Widget + OpenTelemetry | 有 Prometheus `/metrics` | 新增 Channel Adapter 网关 + SSE 流式对话 + OpenTelemetry/Jaeger |

---

## 2. Python 目标技术架构

### 2.1 技术栈选型（全 Python 后端）

- **Web 框架**：FastAPI（REST + SSE 流式响应 `StreamingResponse` + WebSocket）。
- **ORM 与迁移**：SQLAlchemy 2.x + PyMySQL + Alembic（严禁 `create_all` 替代迁移）。
- **异步任务与调度**：Celery 5.4+（Worker + Celery Beat 定时同步/Wiki 增量更新）+ Redis。
- **向量与图存储**：
  - Milvus 2.5+（按 `knowledge_base_id` + `embedding_model_id` 分区/过滤 + `generation` 版本号原子切换）。
  - 图谱存储：初期使用 **MySQL 邻接表 + NetworkX 内存子图**，大规模后无缝切换 Neo4j / NebulaGraph。
- **Agent 与 LLM 编排**：`langchain` / `langgraph`（ReAct 状态机、流式事件输出 `astream_events`、Thinking 推理链透传）。
- **文档解析**：优先通过 gRPC 复用 WeKnora `docreader`（`builtin` / `opendataloader` / `markitdown`），并保留 Python 本地解析器（PyMuPDF、`python-docx`、`openpyxl`、`xmindparser`、DeepSeek V4 Flash 多模态）作为无 gRPC 时的降级实现。
- **沙箱与 MCP**：`mcp` 官方 Python SDK（同时作为 MCP Server 对外暴露知识库检索，及 MCP Client 调用外部工具）；代码/CSV 数据分析沙箱使用隔离 Docker 容器或受限子进程。

### 2.2 目标后端目录演进规划

在现有 `backend/` 基础上做**增量收敛**，避免推倒重来：

```text
backend/
├── app/
│   ├── api/
│   │   ├── auth.py              # 扩展多租户/成员角色管理
│   │   ├── knowledge_bases.py   # 升级为一等公民：KB CRUD、成员权限、策略配置
│   │   ├── documents.py         # 收敛入 KB 作用域（兼容旧路由过渡）
│   │   ├── chat.py              # [新增] 会话管理 + SSE 流式问答 / Agent 对话
│   │   ├── wiki_pages.py        # 扩展发布状态机、Diff、回滚、图谱接口
│   │   ├── connectors.py        # [新增] 外部数据源连接器配置与手动/定时同步
│   │   ├── channels.py          # [新增] IM 机器人（飞书/企微/Slack）Webhook 接入
│   │   └── mcp_server.py        # [新增] MCP Server HTTP/SSE 端点
│   ├── agent/                   # [新增] ReAct 自主推理 Agent 模块
│   │   ├── graph.py             # LangGraph 状态机（Plan → Retrieve → Tool → Synthesize）
│   │   ├── state.py             # AgentState（messages, thinking_steps, citations, tool_calls）
│   │   ├── tools/               # 内置工具：kb_search, graph_search, web_search, python_sandbox, mcp_bridge
│   │   └── sandbox.py           # Docker / 受限环境代码与数据分析沙箱
│   ├── services/
│   │   ├── ingestion/           # [收敛] 统一解析、图片存储、多模态VLM、切片、向量写入
│   │   ├── retrieval/           # [收敛] Dense + BM25 + GraphRAG + RRF + CrossEncoder/MMR Rerank
│   │   ├── graph_rag/           # [新增] 实体/关系抽取、图谱构建与多跳子图检索
│   │   ├── wiki/                # [收敛] wiki_evidence / wiki_generate / wiki_store / 增量更新器
│   │   ├── connectors/          # [新增] GitHub / 飞书 / Notion / Confluence / RSS 同步器
│   │   └── channels/            # [新增] IM 消息格式转换与签名校验
│   └── core/
│       ├── celery_app.py        # 扩展多队列：ingest / wiki / sync
│       └── telemetry.py         # [新增] OpenTelemetry Tracing（兼容 Jaeger/OTLP）
└── db/
    ├── models.py                # Tenant, User, KnowledgeBase, KnowledgeSource, DocumentChunk...
    ├── chat_models.py           # [新增] ChatSession, ChatMessage（含 thinking/citations）
    ├── graph_models.py          # [新增] KgEntity, KgRelation
    ├── connector_models.py      # [新增] DataSourceConnector, SyncJob
    └── wiki_models.py           # 扩展 status (draft/review/published), published_version
```

---

## 3. 分阶段开发实施路线（Roadmap）

### Phase 1：架构收敛与多租户知识库底座（第 1–2 周）

**目标**：消除当前“旧共享 `TechnicalDocument`”与“隔离 `KnowledgeBase`”双轨割裂，确立**知识库（KB）为一等公民**。

1. **数据库模型与迁移（Alembic）**
   - 新增 `Tenant`（租户）与 `KnowledgeBaseMember`（KB 级权限：`owner` / `editor` / `viewer`）。
   - 为 `KnowledgeBase` 增加配置字段：`embedding_model_id`、`chunk_config`（JSON）、`retrieval_config`（JSON）、`active_generation`（当前生效向量代次）。
   - 将原 `TechnicalDocument` / `DocumentChunk` 的结构化字段（`block_type`、`page`、`bbox`、`section_key`、`chunk_role`、`parent_id`、`source_metadata`）整合进统一的分块模型，并强制绑定 `tenant_id` 与 `knowledge_base_id`。
2. **向量存储原子代次管理（解决 [docs/29](file:///docs/29-WeKnora迁移与清理边界.md) 指出的遗留风险）**
   - Milvus 写入必须携带 `knowledge_base_id`、`embedding_model_id` 与 `generation`（整数代次）。
   - 重建索引时先写新 `generation`，校验条数一致后通过 MySQL CAS 更新 `KnowledgeBase.active_generation`，再异步清理旧代次向量。
3. **鉴权与并发锁**
   - 所有接口校验 `Tenant` + `KnowledgeBaseMember` 权限；长耗时操作（PDF 解析、模型生成）释放 DB 连接，写入提交前二次校验权限与来源有效性。

**Phase 1 验收标准**：不同租户/KB 数据物理或逻辑完全隔离；切换 Embedding 模型或重索引不影响线上查询；全量 Alembic `upgrade/downgrade` 通过。

---

### Phase 2：统一多模态解析与高级检索 + GraphRAG（第 3–4 周）

**目标**：补齐 WeKnora 的文档理解深度与多路融合重排能力。

1. **统一解析管线（`services/ingestion/`）**
   - **主解析器**：正式将 [weknora_grpc.py](file:///backend/app/services/weknora_grpc.py) 接入 Celery `ingest` 队列，支持 `builtin` / `opendataloader` / `markitdown` 引擎；解析原始产物通过 [parse_artifacts.py](file:///backend/app/services/parse_artifacts.py) 落盘并记录 SHA-256。
   - **本地 Python 兜底**：无 `docreader` 服务时自动降级到 PyMuPDF + `python-docx` + `openpyxl`（Excel 转 Markdown 表格）+ `xmindparser`。
   - **图片与多模态管线**：提供受鉴权保护的图片访问路由 `/api/knowledge-bases/{kb_id}/assets/{asset_id}`；重写 Markdown 图片引用时同步维护 `source_blocks` 偏移映射；通过 [parse_vision.py](file:///backend/app/services/parse_vision.py) 异步生成图片描述并作为子块写入索引。
2. **检索增强与重排（`services/retrieval/`）**
   - 在现有 `Dense + BM25 → RRF` 基础上，接入 **Reranker 抽象层**（支持 BGE-Reranker HTTP API / Cohere 兼容 / MMR 多样性重排），解决长文档同源块霸榜问题。
3. **GraphRAG 知识图谱链路（`services/graph_rag/`）**
   - 入库阶段：异步任务从父块抽取 `(Subject, Predicate, Object)` 三元组与实体描述，写入 `KgEntity` / `KgRelation` 表（绑定 `knowledge_base_id` 与 `source_chunk_id`）。
   - 检索阶段：从用户 Query 抽取实体 → 在图谱中执行 1–2 跳子图扩展 → 将关联实体描述与对应的 `source_chunk_id` 注入混合检索候选池。

**Phase 2 验收标准**：支持 PDF/Word/Excel/Markdown/图片 5 类以上格式入库；表格保真度与跨页续行通过回归集验证；检索支持 Dense + BM25 + Graph 三路召回 + MMR/Rerank 重排。

---

### Phase 3：ReAct 自主推理 Agent 与多轮对话（第 5–7 周）

**目标**：从“单轮检索问答”升级为 WeKnora 核心的 **ReAct 推理 Agent**，支持流式 Thinking、多工具调用与沙箱分析。

1. **会话持久化（`db/chat_models.py`）**
   - 新增 `ChatSession`（关联 `knowledge_base_ids`、`agent_mode`）与 `ChatMessage`（存储 `role`、`content`、`thinking_trace`、`tool_calls`、`citations`）。
2. **LangGraph ReAct 状态机（`backend/app/agent/graph.py`）**
   ```python
   # 状态机核心流转示意
   # [Query] -> (Plan/Think) -> [Call Tool?]
   #    |-- Yes --> (Execute Tool: kb_search / graph_search / web_search / sandbox / mcp) -> (Observe) -> loop
   #    |-- No  --> (Synthesize Answer with Citations) -> [END]
   ```
   - **Thinking 模式兼容**：适配 DeepSeek-R1 / QwQ 等推理模型的 `reasoning_content` 字段，通过 SSE 事件类型区分推送：
     - `event: thinking`（推理过程增量）
     - `event: tool_call` / `event: tool_result`（检索/工具执行状态）
     - `event: citation`（命中的来源块与页码/bbox）
     - `event: token`（最终回答正文流）
     - `event: done`
3. **内置工具与安全沙箱（`backend/app/agent/tools/`）**
   - `kb_search` / `graph_search`：受当前会话 `knowledge_base_ids` 严格约束。
   - `web_search`：可配置开关（对接 Tavily / DuckDuckGo / Bing）。
   - `python_sandbox`（`sandbox.py`）：针对用户上传的 CSV/Excel，启动无网络或白名单隔离的 Docker 容器（设置 CPU/内存/超时硬限制）执行 Pandas 数据分析并返回图表或统计结果。
4. **MCP 双向集成（`api/mcp_server.py`）**
   - **作为 MCP Server**：使用官方 `mcp` Python SDK 暴露 `search_knowledge_base`、`get_document_outline`、`query_wiki` 工具，供 Cursor / Claude Code / Trae 等 IDE 直接连接。
   - **作为 MCP Client**：允许在 KB/Agent 配置中挂载外部 MCP Server，将外部工具动态注册进 LangGraph 工具列表。

**Phase 3 验收标准**：多跳对比问题能自动拆解为多次子检索并合并引用；SSE 接口能实时输出推理过程与工具调用轨迹；外部 MCP 客户端可成功调用知识库检索。

---

### Phase 4：自维护 Wiki 闭环与知识图谱视图（第 8–9 周）

**目标**：将现有的 Wiki 原型升级为 WeKnora 的“自维护 Wiki 模式”。

1. **Wiki 生命周期与发布状态机**
   - 扩展 `WikiPage` 状态：`draft` → `pending_review` → `published` → `archived`。
   - **自动增量更新**：当 `KnowledgeSource` 新增、更新或删除时，触发 Celery `wiki` 队列任务：识别受影响的 `WikiPage`，生成新版本草稿（`pending_review`），若页面存在人工编辑则保留 Diff 供审核合并，**绝不静默覆盖人工内容**。
2. **跨文档主题聚合与 Wiki 内链**
   - 在单文档摘要（[wiki_generate.py](file:///backend/app/services/wiki_generate.py)）之上，增加跨文档主题聚类任务：自动生成目录索引页（`index`）、概念词条页（`concept`）及双向 `[[slug]]` 内链。
3. **前端 Wiki 工作台**
   - 完善草稿生成触发器、Markdown 预览与证据溯源侧边栏（点击引用高亮对应来源块）、版本 Diff 对比与一键回滚、交互式知识图谱视图（如 ECharts / Cytoscape.js）。

**Phase 4 验收标准**：上传新文档可自动触发关联 Wiki 草稿更新；审核发布后支持版本 Diff 与回滚；所有页面引用均可追溯到真实存在的 `KnowledgeChunk`。

---

### Phase 5：外部数据源同步、多渠道集成与可观测性（第 10–11 周）

**目标**：对齐企业级部署与生态接入能力。

1. **外部数据源自动同步（`services/connectors/` + Celery Beat）**
   - 定义统一 `BaseConnector` 接口（`list_changes(cursor)`、`fetch_content(item_id)`）。
   - 第一批实现：**本地监听目录**、**GitHub Repo**、**RSS/Web 抓取**、**飞书/Notion/Confluence**（通过各平台开放 API）。
   - 对比 `source_sha256` 实现增量更新：仅对变更文件重跑切片与索引，已删除文件同步触发向量与 Wiki 失效清理。
2. **多渠道机器人网关（`api/channels.py`）**
   - 提供统一消息适配层，接入企业微信、飞书机器人、Slack、Telegram Webhook，内部复用 Phase 3 的 Agent 对话接口；同时提供可嵌入第三方网页的轻量 JS Chat Widget。
3. **全链路可观测性与部署**
   - 接入 `opentelemetry-instrumentation-fastapi` + `opentelemetry-exporter-otlp`，将 API → Agent → 检索 → Milvus/MySQL → LLM 调用串联为完整 Trace（对接 Jaeger）。
   - 提供一体化 `docker-compose.yml`（FastAPI + Celery Worker + Celery Beat + MySQL + Redis + Milvus + docreader + Frontend Nginx）。

---

## 4. 关键工程约束与避坑指南

结合本项目历史经验（详见 [docs/29](file:///docs/29-WeKnora迁移与清理边界.md)），实施全量复刻时必须遵守以下红线：

1. **严禁破坏既有测试与隐式依赖**：每次重构或收敛模块前，先运行 `uv run pytest` 与 `uv run ruff check` 确认基线；旧接口在前端完全切换前保留兼容层。
2. **配置与密钥安全**：`Settings` 保持 `extra="forbid"`，禁止将 `.env` 密钥写入日志或文档；`docreader` token 仅在启用 TLS 时允许传输。
3. **长耗时任务与数据库事务解耦**：调用 gRPC 解析、VLM 识图、LLM Agent 推理或外部 Connector 拉取时，**严禁占用数据库连接**；提交前必须重新校验知识库归属与用户权限。
4. **来源偏移与坐标体系一致**：`docreader` 的 `source_blocks` 为 Unicode code point 偏移且 bbox 为左上原点归一化坐标，与 PyMuPDF 的 pt 坐标不可混用；重写 Markdown 图片/表格链接时必须显式维护偏移映射。
5. **非 Mock 真实端到端验收**：任何阶段交付不能仅依赖 SQLite + Fake Model 单测通过，必须使用真实 MySQL + Milvus + Docker 服务完成至少一轮端到端集成验收。
