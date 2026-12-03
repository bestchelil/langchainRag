# WeKnora 全量 Python 复刻：逐文件代码改造方案

> 本文档为 [30-WeKnora全量Python复刻开发文档.md](file:///docs/30-WeKnora全量Python复刻开发文档.md) 的**工程落地细则**，精确到**需要修改/新增的文件路径、类/函数签名、字段定义与核心代码实现**。

---

## 0. 依赖变更（`pyproject.toml`）

在 [pyproject.toml](file:///pyproject.toml) 的 `dependencies` 中追加以下包，随后执行 `uv lock && uv sync --locked`：

```toml
dependencies = [
    # ... 保留现有依赖 ...
    "langgraph>=0.3.0",
    "langchain-community>=0.3.0",
    "mcp>=1.6.0",
    "networkx>=3.4",
    "openpyxl>=3.1.5",
    "xmindparser>=1.0.9",
    "httpx>=0.28.0",
    "opentelemetry-api>=1.30.0",
    "opentelemetry-sdk>=1.30.0",
    "opentelemetry-instrumentation-fastapi>=0.51b0",
    "opentelemetry-exporter-otlp>=1.30.0",
]
```

---

## 1. 配置层改造（`backend/app/config.py`）

在 [backend/app/config.py](file:///backend/app/config.py) 的 `Settings` 类中追加以下配置项（注意 `Settings` 启用了 `extra="forbid"`，`.env` 新增项必须先在此声明）：

```python
class Settings(BaseSettings):
    # ... 保留现有字段 ...

    # —— WeKnora docreader gRPC ——
    docreader_address: str = ""                 # 例如 127.0.0.1:50051；空则走本地 Python 兜底解析
    docreader_engine: str = "builtin"           # builtin | opendataloader | markitdown
    docreader_tls: bool = False
    docreader_auth_token: str = ""
    docreader_proto_dir: str = ""               # 可信生成的 docreader_pb2.py 所在目录
    docreader_timeout: float = 1800.0

    # —— Rerank 重排服务 ——
    rerank_enabled: bool = False
    rerank_base_url: str = ""                   # OpenAI/Cohere/BGE 兼容 /rerank 端点
    rerank_api_key: str = ""
    rerank_model: str = "BAAI/bge-reranker-v2-m3"
    mmr_lambda: float = 0.7                     # 无外部 Rerank 时的本地 MMR 多样性系数

    # —— Agent & 沙箱 ——
    agent_max_steps: int = 8
    web_search_enabled: bool = False
    web_search_provider: str = "duckduckgo"     # duckduckgo | tavily | bing
    web_search_api_key: str = ""
    sandbox_enabled: bool = False
    sandbox_docker_image: str = "python:3.11-slim"
    sandbox_timeout_sec: int = 15

    # —— 可观测性（OpenTelemetry）——
    otel_enabled: bool = False
    otel_exporter_otlp_endpoint: str = "http://localhost:4317"
    otel_service_name: str = "langchainrag-weknora"
```

---

## 2. 数据库 ORM 层与迁移（`backend/db/` & `migrations/`）

### 2.1 修改 `backend/db/models.py`：引入租户 `Tenant`

在 [backend/db/models.py](file:///backend/db/models.py) 中新增 `Tenant` 模型，并为 `User` 绑定 `tenant_id`：

```python
class Tenant(TimestampMixin, Base):
    """多租户隔离边界。"""
    __tablename__ = "tenant"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class User(TimestampMixin, Base):
    # ... 保留现有字段 ...
    tenant_id: Mapped[str | None] = mapped_column(String(36), index=True, nullable=True)
```

### 2.2 修改 `backend/db/knowledge_models.py`：知识库升级为一等公民

在 [backend/db/knowledge_models.py](file:///backend/db/knowledge_models.py) 中扩展 `KnowledgeBase`、`KnowledgeSource`、`KnowledgeChunk`，并新增 `KnowledgeBaseMember`：

```python
class KbRole(str, enum.Enum):
    owner = "owner"
    editor = "editor"
    viewer = "viewer"


class KnowledgeBase(TimestampMixin, Base):
    __tablename__ = "knowledge_base"
    # 现有字段: id, name, created_by
    tenant_id: Mapped[str | None] = mapped_column(String(36), index=True, nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    embedding_model_id: Mapped[str] = mapped_column(String(128), default="BAAI/bge-m3", server_default="BAAI/bge-m3")
    active_generation: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    chunk_config: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    retrieval_config: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class KnowledgeBaseMember(TimestampMixin, Base):
    __tablename__ = "knowledge_base_member"
    __table_args__ = (UniqueConstraint("knowledge_base_id", "user_id", name="uq_kb_member"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    knowledge_base_id: Mapped[str] = mapped_column(String(36), ForeignKey("knowledge_base.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    role: Mapped[KbRole] = mapped_column(Enum(KbRole), default=KbRole.viewer)


class KnowledgeSource(TimestampMixin, Base):
    # 在现有字段基础上补充状态机与来源类型（对齐 TechnicalDocument）
    source_type: Mapped[str] = mapped_column(String(32), default="upload", server_default="upload")  # upload | connector
    connector_id: Mapped[str | None] = mapped_column(String(36), index=True, nullable=True)
    external_id: Mapped[str | None] = mapped_column(String(255), index=True, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="ready", server_default="ready")  # pending | processing | ready | failed
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)


class KnowledgeChunk(TimestampMixin, Base):
    # 在现有字段基础上补充父子块与版面定位字段
    chunk_role: Mapped[str | None] = mapped_column(String(16), nullable=True)  # parent | child
    parent_id: Mapped[str | None] = mapped_column(String(36), index=True, nullable=True)
    block_type: Mapped[str | None] = mapped_column(String(20), nullable=True)  # text | table | image | code
    page: Mapped[int | None] = mapped_column(Integer, nullable=True)
```

### 2.3 修改 `backend/db/wiki_models.py`：Wiki 状态机与发布版本

在 [backend/db/wiki_models.py](file:///backend/db/wiki_models.py) 的 `WikiPage` 增加状态与人工编辑保护标记：

```python
class WikiPage(TimestampMixin, Base):
    # ... 保留现有字段 ...
    status: Mapped[str] = mapped_column(String(24), default="draft", server_default="draft")  # draft | pending_review | published | archived
    published_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    human_edited: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
```

### 2.4 新增三张业务域模型文件

1. **新增 `backend/db/chat_models.py`**：`ChatSession`（`id`, `tenant_id`, `user_id`, `title`, `knowledge_base_ids: JSON`, `agent_mode: str`）与 `ChatMessage`（`id`, `session_id`, `role`, `content`, `thinking_trace`, `tool_calls: JSON`, `citations: JSON`）。
2. **新增 `backend/db/graph_models.py`**：`KgEntity`（`id`, `knowledge_base_id`, `name`, `entity_type`, `description`, `source_chunk_ids: JSON`）与 `KgRelation`（`id`, `knowledge_base_id`, `source_entity_id`, `target_entity_id`, `relation_type`, `weight`, `source_chunk_id`）。
3. **新增 `backend/db/connector_models.py`**：`DataSourceConnector`（`id`, `knowledge_base_id`, `connector_type`, `config_encrypted: Text`, `cron_expr`, `cursor`, `enabled`）与 `SyncJob`（`id`, `connector_id`, `status`, `added_count`, `updated_count`, `deleted_count`, `error_message`）。

### 2.5 更新 `migrations/env.py` 并生成迁移

在 [migrations/env.py](file:///migrations/env.py#L15) 中导入新模型模块，确保 `alembic revision --autogenerate` 能自动识别：

```python
from backend.db import (  # noqa: F401
    chat_models,
    connector_models,
    graph_models,
    knowledge_models,
    models,
    wiki_models,
)
```

执行：`uv run alembic revision --autogenerate -m "weknora_full_schema"` 并校验生成的脚本后 `uv run alembic upgrade head`。

---

## 3. 鉴权扩展与知识库隔离（`security.py` & `knowledge_bases.py`）

### 3.1 修改 `backend/app/security.py`

在 [backend/app/security.py](file:///backend/app/security.py) 中新增知识库级权限校验依赖 `require_kb_role`：

```python
from backend.db.knowledge_models import KbRole, KnowledgeBase, KnowledgeBaseMember


def require_kb_role(*allowed: KbRole):
    """校验当前用户对目标 knowledge_base_id 是否具备指定 KB 角色；系统 admin 默认放行（同租户内）。"""
    def checker(
        knowledge_base_id: str,
        current_user: Annotated[User, Depends(get_current_user)],
        session: Annotated[Session, Depends(get_db)],
    ) -> User:
        kb = session.get(KnowledgeBase, knowledge_base_id)
        if kb is None:
            raise HTTPException(status_code=404, detail="知识库不存在")
        if kb.tenant_id and current_user.tenant_id and kb.tenant_id != current_user.tenant_id:
            raise HTTPException(status_code=403, detail="跨租户访问被拒绝")
        if current_user.role == Role.admin:
            return current_user
        member = session.scalar(
            select(KnowledgeBaseMember).where(
                KnowledgeBaseMember.knowledge_base_id == knowledge_base_id,
                KnowledgeBaseMember.user_id == current_user.id,
            )
        )
        if member is None or member.role not in allowed:
            raise HTTPException(status_code=403, detail="无该知识库操作权限")
        return current_user

    return checker
```

### 3.2 修改 `backend/app/api/knowledge_bases.py`

- 将 `create_knowledge_base` 中的 `require_role(Role.admin)` 放宽为 `require_role(Role.admin, Role.uploader)`，创建 KB 时自动写入 `tenant_id=user.tenant_id` 并在 `KnowledgeBaseMember` 中插入一条 `role=KbRole.owner` 记录。
- 所有 `/{knowledge_base_id}/...` 读接口改为 `Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer))`，写接口改为 `Depends(require_kb_role(KbRole.owner, KbRole.editor))`。
- 新增 `POST /{knowledge_base_id}/members` 与 `DELETE /{knowledge_base_id}/members/{user_id}`（仅 `KbRole.owner` 或 `Role.admin` 可管理成员）。

---

## 4. Milvus 代次原子切换、重排与 GraphRAG

### 4.1 修改 `backend/app/services/isolated_milvus.py`

在 [isolated_milvus.py](file:///backend/app/services/isolated_milvus.py) 中为 `upsert` 与 `search` 增加强制 `generation: int` 过滤，并新增 `delete_stale_generations` 方法：

```python
# upsert() 中每条 row 增加:
"generation": int(record["generation"]),

# search() 签名扩展:
def search(self, *, vector: Sequence[float], top_k: int, filters: dict[str, str | int]) -> list[dict]:
    # 强制校验 filters 包含 {"knowledge_base_id", "embedding_model_id", "generation"}
    # expression 拼接:
    # f'knowledge_base_id == {self._escape(...)} and embedding_model_id == {self._escape(...)} and generation == {int(filters["generation"])}'

def delete_stale_generations(self, *, knowledge_base_id: str, keep_generation: int) -> None:
    self._require_collection()
    expr = f"knowledge_base_id == {self._escape(knowledge_base_id)} and generation != {int(keep_generation)}"
    self._client.delete(collection_name=self.collection_name, filter=expr)
```

### 4.2 新增 `backend/app/services/reranker.py`

实现统一的重排接口，支持外部 Cross-Encoder Rerank API 与本地 MMR（Maximum Marginal Relevance）降级：

```python
# backend/app/services/reranker.py
async def rerank_hits(
    query: str,
    hits: list[dict[str, Any]],
    *,
    top_k: int,
    settings: Settings,
) -> list[dict[str, Any]]:
    """若配置了 rerank_base_url 则调用远程 Rerank 模型；否则执行基于内容去重与分数衰减的 MMR 重排。"""
```

### 4.3 新增 `backend/app/services/graph_rag/`

- `extractor.py`：`async def extract_triples(chunk_content: str, *, model: BaseChatModel) -> list[Triple]`，调用 LLM 以严格 JSON 输出 `(subject, predicate, object, entity_type)`，写入 `KgEntity` / `KgRelation`。
- `retriever.py`：`def graph_search(session: Session, *, knowledge_base_id: str, query_entities: list[str], hops: int = 2, limit: int = 10) -> GraphSearchResult`，利用 `networkx.Graph` 在当前 KB 的实体关系子图上做 BFS 跳数扩展，返回关联实体摘要与 `source_chunk_ids`。

---

## 5. ReAct Agent、SSE 流式对话与 MCP（`backend/app/agent/` & `api/`）

### 5.1 新增 `backend/app/agent/state.py` 与 `backend/app/agent/graph.py`

基于 `langgraph` 构建 ReAct 循环：

```python
# backend/app/agent/state.py
from typing import Annotated, TypedDict
from langchain_core.messages import BaseMessage
from langgraph.graph.message import add_messages


class AgentState(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]
    knowledge_base_ids: list[str]
    user_id: str
    step_count: int
    citations: list[dict]
```

```python
# backend/app/agent/graph.py
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode


def build_agent_graph(model_with_tools, tools: list, *, max_steps: int = 8):
    def reason_node(state: AgentState):
        if state["step_count"] >= max_steps:
            # 强制收敛：不再调用工具，直接汇总回答
            ...
        response = model_with_tools.invoke(state["messages"])
        return {"messages": [response], "step_count": state["step_count"] + 1}

    def should_continue(state: AgentState) -> str:
        last = state["messages"][-1]
        if getattr(last, "tool_calls", None) and state["step_count"] < max_steps:
            return "tools"
        return END

    graph = StateGraph(AgentState)
    graph.add_node("reason", reason_node)
    graph.add_node("tools", ToolNode(tools))
    graph.add_edge(START, "reason")
    graph.add_conditional_edges("reason", should_continue, {"tools": "tools", END: END})
    graph.add_edge("tools", "reason")
    return graph.compile()
```

### 5.2 新增 `backend/app/agent/tools/` 与 `sandbox.py`

- `kb_tools.py`：封装 `kb_search(query, top_k)` 与 `graph_search(entity)`，内部绑定当前会话的 `knowledge_base_ids` 与 `active_generation`，确保工具无法越权查询其他知识库。
- `sandbox.py`：`run_python_sandbox(code: str, data_files: dict[str, Path]) -> SandboxResult`，通过 `subprocess.run(["docker", "run", "--rm", "--network=none", "--memory=512m", "--cpus=1", ...])` 在无网隔离容器中执行数据分析脚本并捕获 stdout/图表产物。

### 5.3 新增 `backend/app/api/chat.py`

- `POST /api/chat/sessions`：创建会话（绑定 `knowledge_base_ids`、`agent_mode="react" | "rag"`）。
- `POST /api/chat/sessions/{session_id}/messages`：返回 `StreamingResponse(..., media_type="text/event-stream")`。内部遍历 `graph.astream_events(initial_state, version="v2")`，将 DeepSeek-R1/QwQ 的 `reasoning_content` 转为 `event: thinking`，工具调用转为 `event: tool_call` / `event: tool_result`，正文流转为 `event: token`，结束后将完整消息与 `citations` 落库 `ChatMessage`。

### 5.4 新增 `backend/app/api/mcp_server.py`

使用官方 `mcp.server.fastmcp.FastMCP` 创建 MCP Server 实例，注册 `@mcp.tool() def search_knowledge_base(kb_id: str, query: str, top_k: int = 5)` 与 `@mcp.tool() def query_wiki(kb_id: str, slug: str)`，通过 Bearer Token 校验用户权限后挂载到 FastAPI `/mcp` 路径。

---

## 6. Wiki 增量更新、外部数据源同步与 IM 渠道

### 6.1 修改 `backend/app/services/pipeline.py` & `backend/app/services/wiki_store.py`

- **文档入库联动 Wiki**：在 [pipeline.py](file:///backend/app/services/pipeline.py) 的 `_ingest_locked` 成功完成索引后，投递异步任务 `sync_wiki_for_source_task.delay(knowledge_base_id, source_id)`。
- **人工编辑保护**：在 [wiki_store.py](file:///backend/app/services/wiki_store.py) 更新页面时，若 `WikiPage.human_edited is True` 且触发源为自动任务，则只写入新 `WikiRevision` 并将 `WikiPage.status` 置为 `"pending_review"`，保留当前已发布的 `published_version` 不变。

### 6.2 新增 `backend/app/services/connectors/` 与 `backend/app/core/celery_app.py`

- 在 `connectors/base.py` 定义 `BaseConnector(ABC)`（`list_items(cursor)`、`fetch_item(external_id)`）。
- 实现 `local_dir.py`、`github.py`、`rss.py`、`feishu.py`。
- 在 [celery_app.py](file:///backend/app/core/celery_app.py) 的 `include` 中增加 `"backend.app.services.connectors.tasks"` 与 `"backend.app.services.wiki.tasks"`，并配置 `beat_schedule` 定时扫描启用的 `DataSourceConnector`，对比 `source_sha256` 执行增量入库或软删。

### 6.3 新增 `backend/app/api/channels.py` & `backend/app/core/telemetry.py`

- `channels.py`：提供 `/api/channels/feishu/webhook`、`/api/channels/wecom/webhook`、`/api/channels/slack/events`，验签后将消息映射为指定知识库的 `ChatSession` 并调用 Agent 同步/异步回复。
- `telemetry.py`：封装 `setup_telemetry(app: FastAPI, settings: Settings)`，在 `settings.otel_enabled=True` 时执行 `FastAPIInstrumentor.instrument_app(app)`。
- 在 [factory.py](file:///backend/app/factory.py) 的 `create_app()` 中注册 `chat.router`、`connectors.router`、`channels.router`、MCP 挂载及 `setup_telemetry(app, settings)`。

---

## 7. 前端模块对接（`frontend/src/`）

1. **新增模块 `frontend/src/modules/chat/`**（替代或升级现有 `ask` 模块）：
   - 对接 `POST /api/chat/sessions/{id}/messages` 的 `EventSource` / `fetch` 流式读取，渲染可折叠的 **Thinking 推理面板**、**工具调用状态条**、**行内 Citation 溯源气泡**（点击弹窗展示原文页码与 bbox 高亮）。
2. **扩展 `frontend/src/modules/knowledge/`**：
   - 增加成员权限管理 Tab、连接器（Connector）配置与手动同步按钮、Wiki 发布审核/Diff 对比视图，以及基于 ECharts 的知识图谱可视化组件。
3. **更新 [registry.ts](file:///frontend/src/modules/registry.ts)**：将 `chatModule` 注册进 `modules` 数组并配置导航顺序。
