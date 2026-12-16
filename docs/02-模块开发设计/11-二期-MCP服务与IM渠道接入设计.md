# 二期 Extension-3C 模块开发设计文档：MCP Server 与 IM Channels 接入

> **状态**：✅ 已完成并验证（104 项单测 / 81.87% 覆盖率 / `ruff` & `pyrefly` 零错误）  
> **所属阶段**：二期 Extension-3C（MCP Server & 飞书 / 企微 / 钉钉 IM 渠道机器人）  
> **遵循规范**：`docs/02-模块开发设计/06-二期扩展接入规范.md`（第二章红线约束 & 第 5.2 节 MCP Server & Channels 接入规范）  
> **规划核心路径**：`backend/db/integration_models.py`、`migrations/versions/`、`backend/app/config.py`、`backend/app/services/mcp/`、`backend/app/services/channels/`、`backend/app/api/mcp_server.py`、`backend/app/api/channels.py`、`backend/app/api/knowledge_bases.py`、`backend/app/factory.py`、`tests/`

---

## 1. 模块目标与职责

### 1.1 模块目标
在已完成多知识库隔离检索（`HybridGraphRetriever` / `MySQLGraphStore`）、统一问答服务（`KnowledgeQAService`）与外部数据源同步（Extension-3A/3B）的基础上，落地 **二期 Extension-3C：MCP Server & IM Channels 接入**。使平台既能通过标准化 **Model Context Protocol (MCP)** 向外部 IDE/Agent 客户端提供受控只读的知识检索与图谱查询能力，又能通过 **飞书 / 企业微信 / 钉钉** 机器人将受控 RAG 问答能力安全延伸至团队协作群聊。

### 1.2 核心职责
1. **MCP Server 独立只读协议层（`backend/app/services/mcp/` + `backend/app/api/mcp_server.py`）**：
   - 受 `Settings.mcp_enabled` 显式开关控制（关闭时接口返回 `503`）；
   - 通过独立 `McpApiToken`（仅存 SHA-256 哈希，绑定 `tenant_id` 与受控 `knowledge_base_ids`）进行鉴权，权限严格锁定为 `viewer` 只读；
   - 基于 JSON-RPC 2.0（`initialize`、`tools/list`、`tools/call`）暴露 `search_knowledge` 与 `query_graph` 工具，内部统一调用 `HybridGraphRetriever` 与 `MySQLGraphStore`（零旁路）。
2. **IM Channels 安全接入层（`backend/app/services/channels/` + `backend/app/api/channels.py`）**：
   - 受 `Settings.channels_enabled` 显式开关控制；
   - 支持 `feishu`（飞书）、`wecom`（企业微信）、`dingtalk`（钉钉）三类平台 Webhook 验签与防重放时间戳窗口（默认 300 秒）+ Nonce 去重；
   - 渠道密钥复用 `connectors/crypto.py` Encrypt-then-MAC 加密落库、API 返回严格脱敏；
   - 将外部会话映射至受控 `ChatSession(agent_mode="rag")`，复用 `KnowledgeQAService` 非流式回答并写入 `AuditLog` 审计日志。

---

## 2. 功能需求及边界

### 2.1 本阶段包含（In Scope）
- **数据库模型与 Alembic 迁移（`backend/db/integration_models.py`）**：
  - `mcp_api_token`：Token 名称、前缀、`token_hash`（唯一索引）、`tenant_id`、`created_by`、`knowledge_base_ids`（JSON）、`enabled`、`expires_at`、`last_used_at`；
  - `im_channel`：关联 `knowledge_base_id`（外键 `ON DELETE CASCADE`）、`platform`（`feishu` | `wecom` | `dingtalk`）、`name`、`config_json`、`secrets_encrypted`、`enabled`、`last_event_at`；
  - `im_channel_session_map`：关联 `channel_id` 与外部 `external_chat_id` -> 内部 `chat_session_id` 的确定性映射。
- **MCP 管理与协议接口**：
  - 管理接口（`/api/mcp/tokens*`，校验管理员或 KB `owner` 权限）：创建 Token（仅创建时返回一次明文 `mcp_...`）、列出（仅返回前缀与绑定 KB）、吊销/删除；
  - 协议端点（`POST /api/mcp`）：实现 JSON-RPC 2.0 `initialize`、`ping`、`tools/list`、`tools/call`（`search_knowledge`、`query_graph`），每次调用均二次校验授权 KB 归属与 `AuditLog` 记录。
- **IM Channels 管理与 Webhook 回调接口**：
  - 管理接口（`/api/knowledge-bases/{kb_id}/channels*`，遵循 `require_kb_role`）：CRUD 与凭据脱敏；
  - 回调接口（`POST /api/channels/webhook/{channel_id}`）：无需用户 JWT，由平台签名 + 防重放时间戳 + Nonce 鉴权，支持飞书 URL Verification 握手与文本提问问答回复，写入 `AuditLog`。

### 2.2 本阶段边界（Out of Scope）
- **MCP 不提供任何写入/修改/删除知识库的工具**：严格遵循只读 `viewer` 原则。
- **IM Channels 强制锁定 `agent_mode="rag"`**：外部群消息不触发 ReAct 工具循环或沙箱代码执行，防范提示词注入越权。
- **不做第三方平台主动 OAuth 扫码登录**：Webhook 回调基于平台签名密钥验证。

---

## 3. 整体实现思路

### 3.1 为什么 MCP Token 必须独立于用户 JWT 且仅存 SHA-256 哈希？
- **原因（Why）**：外部 MCP 客户端（如 Cursor / Claude Desktop）需要长期配置在本地配置文件中，若直接使用用户 JWT 一方面会暴露用户的全量写权限，另一方面无法针对单个客户端细粒度吊销或限制可见知识库范围。
- **做法（How）**：签发 `mcp_<32字节随机URL安全串>`，仅在创建响应返回一次明文；数据库仅存储 `sha256(token)` 与 `token_prefix`（如 `mcp_ab12...`），并绑定 `tenant_id` 与 `knowledge_base_ids` 白名单，任何检索请求均不得越出该白名单。

### 3.2 为什么 `search_knowledge` 与 `query_graph` 必须经由 `HybridGraphRetriever` / `MySQLGraphStore`？
- **原因（Why）**：遵守《06-二期扩展接入规范》第二章红线 2，防止绕过 `KnowledgeSource.status == "ready"` 权威校验或泄露未就绪/已删除文档向量。
- **做法（How）**：`search_knowledge` 内部调用 `HybridGraphRetriever.retrieve(query=..., knowledge_base_ids=authorized_kb_ids)` 返回结构化 `EvidenceBundle` 片段与引用；`query_graph` 内部调用 `MySQLGraphStore.search_subgraph(...)` 仅查询授权且开启图谱的知识库。

### 3.3 为什么 IM Webhook 必须同时校验签名、时间戳窗口与 Nonce？
- **原因（Why）**：Webhook 暴露在公网无 JWT 保护，若仅校验静态 Token 或忽略时间戳，攻击者可截获历史请求重放消耗 LLM 配额；若不做 Nonce 去重，平台重试推送会导致重复问答刷屏。
- **做法（How）**：抽象统一 `verify_channel_request(platform, headers, raw_body, secrets, now_ts, replay_cache)`：
  - 飞书：`X-Lark-Request-Timestamp` + `X-Lark-Request-Nonce` + `X-Lark-Signature`（SHA256(`timestamp + nonce + encrypt_key + body`)）；
  - 钉钉：`timestamp` + `sign`（HMAC-SHA256(`timestamp + "\n" + app_secret`, `app_secret`) Base64）；
  - 企业微信：支持 HMAC-SHA256 / SHA1 签名校验 + `timestamp` + `nonce`；
  - 统一校验 `abs(now_ts - req_ts) <= settings.channel_replay_window_sec`（默认 300s）与 Nonce 进程/缓存去重。

---

## 4. 核心执行流程

```mermaid
sequenceDiagram
    participant Client as "MCP Client / IM 平台"
    participant API as "FastAPI (/api/mcp 或 /api/channels/webhook/{id})"
    participant Auth as "McpToken 校验 / 平台签名+防重放"
    participant Core as "HybridGraphRetriever / KnowledgeQAService"
    participant DB as "MySQL (Session / AuditLog)"

    Client->>API: "JSON-RPC tools/call 或 Webhook 事件"
    API->>Auth: "校验开关、Token 哈希/签名、时间戳窗口、Nonce"
    Auth-->>API: "授权上下文 (tenant_id, kb_ids)"
    API->>Core: "执行受控只读检索 / RAG 非流式问答"
    Core-->>API: "EvidenceBundle / Answer + Citations"
    API->>DB: "记录 AuditLog (含来源平台/IP)"
    API-->>Client: "JSON-RPC Result / 平台格式化回复"
```

---

## 5. 数据结构与配置设计

### 5.1 新增数据库表（`backend/db/integration_models.py` + Alembic 迁移）
1. **`mcp_api_token`**：`id`、`name`、`token_prefix`、`token_hash`（唯一）、`tenant_id`、`created_by`、`knowledge_base_ids(JSON)`、`enabled`、`expires_at`、`last_used_at`。
2. **`im_channel`**：`id`、`knowledge_base_id`（FK `knowledge_base.id` `ON DELETE CASCADE`）、`platform`、`name`、`config_json(JSON)`、`secrets_encrypted`、`enabled`、`last_event_at`。
3. **`im_channel_session_map`**：`id`、`channel_id`（FK `im_channel.id` `ON DELETE CASCADE`）、`external_chat_id`、`chat_session_id`（唯一约束 `uq_channel_ext_chat(channel_id, external_chat_id)`）。

### 5.2 `Settings` 新增配置（`backend/app/config.py`）
- `mcp_enabled: bool = False`
- `channels_enabled: bool = False`
- `channel_replay_window_sec: int = Field(default=300, ge=30, le=3600)`

---

## 6. 核心类、函数及接口设计
- `backend/app/services/mcp/server.py`：`create_mcp_token`、`authenticate_mcp_token`、`handle_mcp_jsonrpc`（实现 `initialize`、`ping`、`tools/list`、`tools/call`）。
- `backend/app/services/channels/verifier.py`：`ReplayProtector`、`verify_feishu_signature`、`verify_dingtalk_signature`、`verify_wecom_signature`。
- `backend/app/services/channels/dispatcher.py`：`handle_channel_webhook`（验签 -> 解析文本问题 -> 查找/创建 `ChatSession(agent_mode="rag")` -> 调用 `KnowledgeQAService.answer` -> 落库消息与 `AuditLog`）。
- `backend/app/api/mcp_server.py` & `backend/app/api/channels.py`：挂载至 `backend/app/factory.py`；在 `knowledge_bases.py` `delete_knowledge_base` 同步清理 `im_channel_session_map` 与 `im_channel`。

---

## 7. 与其他模块的交互方式
- 复用 `backend/app/services/connectors/crypto.py` 加解密与脱敏 IM 渠道密钥；
- 复用 `HybridGraphRetriever`、`MySQLGraphStore` 与 `KnowledgeQAService`；
- 复用 `AuditLog` 记录 MCP 调用与 IM Webhook 提问审计。

---

## 8. 异常处理与边界情况
- `mcp_enabled=False` / `channels_enabled=False` 时返回 `503`；
- MCP Token 过期、禁用、越权访问未绑定 KB 时返回 `401`/`403`；
- IM 签名错误、时间戳超时或 Nonce 重放一律返回 `401`/`403` 并拒绝处理；
- 未配置向量库或 LLM 时降级返回受控错误或测试注入依赖，不崩溃进程。

---

## 9. 测试方案及验收标准
- **`tests/test_migrations.py`**：验证 `mcp_api_token`、`im_channel`、`im_channel_session_map` 升降级可逆；
- **`tests/test_mcp_and_channels.py`**：
  - MCP Token 创建（仅一次明文）、只读隔离、跨租户/未授权 KB 拦截、`tools/list` 与 `tools/call`（`search_knowledge`、`query_graph`）端到端验证；
  - 飞书/钉钉/企微签名验证、过期时间戳拦截、Nonce 重放拦截、URL Challenge 握手、RAG 问答闭环与 `AuditLog` 落库；
- 全量门禁：`pytest --cov`（`>= 80%`）、`ruff check .`、`pyrefly check`、`npm run build`。

---

## 10. 后续扩展方向
- 在前端系统设置与知识库设置页增加 MCP Token 与 IM 渠道可视化管理面板；
- 支持飞书/企微异步卡片回调（先秒回占位再更新结果）。
