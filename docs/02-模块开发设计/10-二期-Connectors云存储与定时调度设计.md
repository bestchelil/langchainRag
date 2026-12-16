# 二期 Extension-3B 模块开发设计文档：云存储 / 协同平台 Connectors 与定时巡检调度

> **状态**：✅ 已完成并验证（102 项单测 / 81.76% 覆盖率 / `ruff` & `pyrefly` 零错误 / `vue-tsc -b && vite build` 通过）  
> **所属阶段**：二期 Extension-3B（激活 `s3` / `notion` 连接器与 `cron_expr` 定时调度）  
> **遵循规范**：`docs/02-模块开发设计/06-二期扩展接入规范.md`（第二章红线约束 & 第 5.1 节外部数据源 Connectors 接入规范）  
> **规划核心路径**：`backend/app/config.py`、`backend/app/core/celery_app.py`、`backend/app/services/connectors/`（`s3.py`、`notion.py`、`cron.py`、`registry.py`、`tasks.py`、`__init__.py`）、`backend/app/api/connectors.py`、`frontend/src/views/knowledge/connectors/ConnectorManagerView.vue`、`tests/`

---

## 1. 模块目标与职责

### 1.1 模块目标
在 Extension-3A 已建立的统一连接器数据底座（`data_source_connector`、`connector_sync_job`）、Encrypt-then-MAC 凭据加密脱敏、零旁路 Phase 2 入库/删除主干道与 `local_dir`/`web_crawl` 适配器基础上，落地 **二期 Extension-3B**：激活已预留的 **`s3`**（兼容 AWS S3 / MinIO / OSS）与 **`notion`** 只读连接器，并启用基于 `DataSourceConnector.cron_expr` 的 **定时巡检调度**，实现外部云存储与协同文档的无人值守增量同步。

### 1.2 核心职责
1. **激活 `S3Connector`（`backend/app/services/connectors/s3.py`）**：
   - 通过标准库 AWS Signature V4 请求签名（无需强绑重型第三方 SDK）及可注入 `S3Client` 协议，实现 `ListObjectsV2` 分页扫描与 `GetObject` 只读拉取；
   - 基于 `ETag` 增量游标识别未变更对象（纳入 `skipped_unchanged_ids`），仅拉取新增或变更对象，删除对象由 `sync_connector` Step 1 自动撤回。
2. **激活 `NotionConnector`（`backend/app/services/connectors/notion.py`）**：
   - 基于 Notion REST API（`search` / `databases/{id}/query` / `blocks/{id}/children`）及可注入 HTTP 客户端实现只读拉取；
   - 将 Notion 页面属性与多级 Block 树（标题、段落、列表、代码块、引用、待办等）确定性转换为规范 Markdown 文档，基于 `last_edited_time` 游标跳过未变更页面（免去 N+1 Block 请求）。
3. **启用 `cron_expr` 校验与 Celery Beat 定时巡检（`backend/app/services/connectors/cron.py` & `tasks.py`）**：
   - 在创建/更新连接器时严格校验 5 段标准 Cron 表达式（分 时 日 月 周，支持 `*`、`*/n`、范围与逗号列表）；
   - 新增周期调度任务 `dispatch_scheduled_connector_syncs`，在 `celery_app.py` 注册每分钟 Beat 巡检，筛选 `enabled=True` 且命中当前分钟窗口的连接器，结合防重入判断投递 `sync_connector_task(..., trigger_type="scheduled")`。
4. **前端界面对齐（`ConnectorManagerView.vue`）**：
   - 开放 `s3` 与 `notion` 连接器类型选择、对应配置与加密凭据表单项，以及 `cron_expr` 定时同步表达式输入与展示。

---

## 2. 功能需求及边界

### 2.1 本阶段包含（In Scope）
- **S3 对象存储连接器（`s3`）**：
  - 支持 `bucket`、`prefix`、`region`、`endpoint_url`（可选，兼容 MinIO/COS/OSS）、`extensions`、`max_objects`；
  - 凭据 `access_key_id`、`secret_access_key`、`session_token`（可选）全部经 `secrets_encrypted` 加密落库、GET 严格脱敏；
  - `endpoint_url` 默认执行 `validate_safe_public_url` SSRF 校验；受服务端开关 `Settings.connector_s3_allow_private_endpoints` 控制是否允许私有 MinIO 内网地址。
- **Notion 协同文档连接器（`notion`）**：
  - 支持 `database_ids`（可选）、`page_ids`（可选，均为空时通过 `/v1/search` 拉取集成可见页面）、`max_pages`、`max_block_depth`；
  - 凭据 `integration_token` 加密存储与脱敏；
  - `last_edited_time` 游标增量对比，未变更页面直接进入 `skipped_unchanged_ids`。
- **定时调度（`cron.py` + `tasks.py`）**：
  - 5 段 Cron 表达式校验与匹配；
  - `dispatch_scheduled_connector_syncs` 周期巡检任务及 `celery_app.py` `beat_schedule` 配置；
  - 同一连接器在同一分钟窗口内或已有 `pending`/`running` 任务时不重复投递。
- **前端表单扩展**：
  - `ConnectorManagerView.vue` 新增 `s3`、`notion` 表单字段与 `cron_expr` 输入。

### 2.2 本阶段边界（Out of Scope）
- **不新增数据库表或修改现有表结构**：Extension-3A 已在 `data_source_connector` 预留 `cron_expr`、`cursor_state` 与 `secrets_encrypted`，本阶段零 Alembic 迁移。
- **不做双向写回或 Webhook 实时推送**：继续保持只读定时/手动增量拉取；MCP Server 与 IM Channels 留待 Extension-3C。

---

## 3. 整体实现思路

### 3.1 为什么 `S3Connector` 采用标准库 AWS SigV4 签名 + 可注入协议，而不强依赖 `boto3`？
- **原因（Why）**：当前离线/内网交付环境 `uv.lock` 未包含 `boto3`/`botocore`，直接引入重型云 SDK 会扩大依赖体积并增加容器构建耗时；而 S3 `ListObjectsV2` 与 `GetObject` 仅需标准的 AWS Signature Version 4（HMAC-SHA256）与 XML 解析（`xml.etree.ElementTree`）。
- **做法（How）**：在 `s3.py` 中用标准库实现轻量 `SigV4` 签名器与 XML 响应解析器，并定义可注入的 `S3Transport` 协议，既能直接对接 AWS S3 / MinIO / 阿里云 OSS，又能在 `pytest` 中 100% 离线 Mock 验证。

### 3.2 为什么 `S3Connector` 的 `endpoint_url` 需要独立的私有内网白名单开关？
- **原因（Why）**：公网 SaaS 部署时 `endpoint_url` 若不校验 SSRF 会被用于探测内网服务；但企业私有化部署经常需要对接同 VPC 或同 Docker 网络下的 MinIO（如 `http://minio:9000`）。
- **做法（How）**：在 `Settings` 新增 `connector_s3_allow_private_endpoints: bool = False`。默认关闭时强制 `validate_safe_public_url`；仅当运维显式开启时放行内网/容器服务名端点（仍强制拦截 `169.254.169.254` 云元数据地址与非 `http/https` 协议）。

### 3.3 为什么 `NotionConnector` 基于 `last_edited_time` 跳过未变更页面，且能识别删除？
- **原因（Why）**：Notion 每个页面正文需要递归调用 `/v1/blocks/{id}/children`，若每次全量重拉全部页面 Block 树，极易触发 Notion API 速率限制（3 req/s）。
- **做法（How）**：第一阶段先通过 `search` / `databases/{id}/query` / `pages/{id}` 汇总当前可见页面清单及 `last_edited_time`；与 `cursor["pages"][page_id]["last_edited_time"]` 一致的页面直接计入 `skipped_unchanged_ids`（不拉取 Block，也不在 Step 1 被误删）；仅对新增或编辑时间变化的页面拉取 Block 树转 Markdown 并进入 Phase 2 入库管道。

### 3.4 为什么采用“每分钟 Beat 巡检 + 同分钟防重入”而不是动态修改 Celery Beat？
- **原因（Why）**：连接器由用户在 Web UI 动态增删改，若每次修改 `cron_expr` 都去重写 Celery Beat 进程内存/文件，在多 Worker/API 分离部署下极难同步。
- **做法（How）**：在 `celery_app.py` 注册固定每分钟一次的 `dispatch_scheduled_connector_syncs` 任务；执行时遍历 `enabled=True` 且 `cron_expr` 非空的连接器，判断 `cron_matches(cron_expr, now_utc)`，并检查最近一次 `ConnectorSyncJob` 是否处于 `pending`/`running` 或已在同一分钟窗口触发，避免重复入队。

---

## 4. 核心执行流程

### 4.1 定时巡检调度与 S3/Notion 增量拉取流程

```mermaid
flowchart TD
    Beat["Celery Beat (每分钟触发)\ndispatch_scheduled_connector_syncs"] --> Query["查询 enabled=True 且\ncron_expr 非空的连接器"]
    Query --> Match{"cron_matches(cron_expr, now_utc)\n且无 pending/running/同分钟任务?"}
    Match -- "否" --> SkipConn["跳过该连接器"]
    Match -- "是" --> CreateJob["创建 ConnectorSyncJob\n(trigger_type='scheduled', status='pending')"]
    CreateJob --> Delay["投递 sync_connector_task.delay(kb_id, conn_id, job_id)"]

    Delay --> Run["sync_connector (持 connector_lock)"]
    Run --> Dispatch{"connector_type?"}
    Dispatch -- "s3" --> S3Fetch["ListObjectsV2 (SigV4)\n比对 ETag 跳过未变对象\nGetObject 下载变更对象"]
    Dispatch -- "notion" --> NotionFetch["Query/Search 页面清单\n比对 last_edited_time 跳过未变页\n递归拉取 Block 转 Markdown"]
    S3Fetch --> Pipeline["Step 1 删失效 -> Step 2 碰撞协调\n-> Phase 2 stage_kb_source + run_kb_source_pipeline"]
    NotionFetch --> Pipeline
```

---

## 5. 数据结构与配置设计

> **说明**：本阶段**不新增数据库表或修改列**，复用 `data_source_connector` 与 `connector_sync_job`。

### 5.1 新增连接器配置 Schema

| 类型 | `config`（非敏感字段） | `secrets`（加密存储字段） |
| --- | --- | --- |
| `s3` | `bucket: str`、`prefix: str = ""`、`region: str = "us-east-1"`、`endpoint_url?: str`、`extensions?: list[str]`、`max_objects: int = 200` | `access_key_id: str`、`secret_access_key: str`、`session_token?: str` |
| `notion` | `database_ids?: list[str]`、`page_ids?: list[str]`、`max_pages: int = 100`、`max_block_depth: int = 3` | `integration_token: str` |

### 5.2 `Settings` 扩展（`backend/app/config.py`）
- `connector_s3_allow_private_endpoints: bool = False`：是否允许 S3 `endpoint_url` 指向私有内网（如本地/Docker MinIO）；云元数据地址始终禁止。
- `connector_schedule_enabled: bool = True`：是否启用定时巡检分发任务 `dispatch_scheduled_connector_syncs`。

---

## 6. 核心类、函数及接口设计

### 6.1 Cron 解析与校验（`backend/app/services/connectors/cron.py`）
- `validate_cron_expr(expr: str) -> str`：校验标准 5 段 Cron（`minute hour day month weekday`），支持 `*`、`*/step`、`a-b`、`a-b/step` 及逗号枚举；非法抛出 `ValueError`。
- `cron_matches(expr: str, dt: datetime) -> bool`：判断指定 UTC 时间（精确到分钟）是否命中该表达式。

### 6.2 `S3Connector`（`backend/app/services/connectors/s3.py`）
- `S3Transport` 协议 / 默认 SigV4 HTTP 实现（`urllib.request` + HMAC-SHA256 SigV4）；
- `validate_config(config, secrets, *, settings)`：校验 `bucket` 非空、`endpoint_url` 安全（受 `connector_s3_allow_private_endpoints` 控制，始终拦截 `169.254.169.254`）、`extensions` 归属 `SUPPORTED_EXTENSIONS`、`max_objects` 上限；
- `fetch_items(cursor)`：分页 `ListObjectsV2`，过滤目录标记与不支持扩展名；比对 `cursor["objects"][key]["etag"]`，未变更计入 `skipped_unchanged_ids`，新增/变更调用 `GetObject` 构造 `ConnectorItem(external_id=key, filename=Path(key).name, content=..., etag=...)`。

### 6.3 `NotionConnector`（`backend/app/services/connectors/notion.py`）
- `NotionTransport` 协议 / 默认 `urllib.request` 实现（携带 `Authorization: Bearer {integration_token}` 与 `Notion-Version: 2022-06-28`）；
- `validate_config(config, secrets, *, settings)`：校验 `database_ids`/`page_ids` 格式、`max_pages`、`max_block_depth`；
- `blocks_to_markdown(blocks)`：将 Notion Block 树渲染为结构化 Markdown；
- `fetch_items(cursor)`：拉取页面元信息，比对 `last_edited_time` 决定进入 `skipped_unchanged_ids` 或拉取 Block 树生成 `ConnectorItem(external_id=page_id, filename=f"{safe_title}.md", content=md_bytes)`。

### 6.4 调度任务与 API 校验
- `backend/app/services/connectors/tasks.py`：新增 `dispatch_scheduled_connector_syncs(now_iso: str | None = None)`（支持传入时间便于离线单测）；
- `backend/app/core/celery_app.py`：在 `beat_schedule` 注册每 60 秒执行 `backend.app.services.connectors.tasks.dispatch_scheduled_connector_syncs`；
- `backend/app/api/connectors.py`：创建/更新连接器时若传入非空 `cron_expr`，调用 `validate_cron_expr` 校验，非法返回 `422`。

---

## 7. 与其他模块的交互方式
- 复用 `sync_connector`、Phase 2 `stage_kb_source` / `run_kb_source_pipeline` / `delete_kb_source`、Phase 4 GraphRAG 与 Extension-2 Auto-Wiki 联动，零旁路。
- 前端 [ConnectorManagerView.vue](file:///d:/Desktop/DemoProject/langchainRag/frontend/src/views/knowledge/connectors/ConnectorManagerView.vue) 在创建/编辑弹窗中增加 `s3` / `notion` 选项、`cron_expr` 输入框与对应凭据字段（遵循掩码保留/清除规则）。

---

## 8. 异常处理与边界情况

| 异常场景 | 处理策略 |
| --- | --- |
| `s3` 传入非法 `endpoint_url` 或私有地址（未开启开关）或云元数据 IP | 配置期与运行期均拦截并抛出 `ConnectorSecurityError`（API 返回 `422`） |
| `s3` 缺少凭据或上游返回 403/404/XML 错误 | 捕获为单次任务 `failed`，保留已有 `KnowledgeSource` 完好 |
| `notion` 单页 Block 拉取失败或遇到 429 限流 | 单页记入 `fetch_errors` / `item_errors`，其余页面正常同步 |
| `cron_expr` 格式错误（如段数不为 5 或数值越界） | API `POST`/`PATCH` 校验拦截并返回 `422` |
| 调度器在同分钟重复运行或上一轮仍在运行 | 检查活跃任务与同分钟已触发记录，自动跳过防重入 |

---

## 9. 测试方案及验收标准
1. **`tests/test_connectors_ext3b.py`（新增离线单元测试）**：
   - `cron.py`：合法/非法 5 段表达式校验与时间匹配边界（`*/5`、范围、周日 `0`/`7` 等）；
   - `S3Connector`：Mock `S3Transport` 验证 SigV4 签名生成、XML 分页、`ETag` 增量跳过、`endpoint_url` SSRF 拦截与私有 MinIO 开关、端到端 `sync_connector` 新增/更新/删除；
   - `NotionConnector`：Mock `NotionTransport` 验证 `last_edited_time` 增量跳过、Block 树转 Markdown、单页错误隔离与删除撤回；
   - `dispatch_scheduled_connector_syncs`：验证命中 Cron 时创建 `trigger_type="scheduled"` 任务并防同分钟重复触发；
   - API 层校验 `s3`/`notion` 创建（不再返回 `501`）、凭据脱敏与非法 `cron_expr` 返回 `422`。
2. **全量质量门禁**：
   - `.venv\Scripts\python.exe -m pytest --cov --cov-report=term-missing`（`>= 80%`）
   - `.venv\Scripts\ruff.exe check .`（0 错误）
   - `.venv\Scripts\pyrefly.exe check`（0 错误）
   - `Set-Location frontend; npm run build`（0 错误）

---

## 10. 后续扩展方向
- **Extension-3C**：基于 `06-二期扩展接入规范.md` 第 5.2 节落地 **MCP Server** 与 **IM Channels**（飞书 / 企业微信 / 钉钉机器人）。
