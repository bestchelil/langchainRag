# 二期 Extension-3A 模块开发设计文档：外部数据源 Connectors 自动增量同步接入

> **状态**：✅ 已完成并验证（98 项单测 / 82.88% 覆盖率 / `ruff` & `pyrefly` 零错误 / `vue-tsc -b && vite build` 通过）  
> **所属阶段**：二期 Extension-3A（外部数据源 Connectors 自动增量同步）  
> **遵循规范**：`docs/02-模块开发设计/06-二期扩展接入规范.md`（第二章红线约束 & 第 5.1 节外部数据源 Connectors 接入规范）  
> **规划核心路径**：`backend/db/connector_models.py`、`migrations/versions/`、`backend/app/config.py`、`backend/app/core/celery_app.py`、`backend/app/services/connectors/`（`__init__.py`、`crypto.py`、`security.py`、`base.py`、`local_dir.py`、`web_crawl.py`、`registry.py`、`sync.py`、`tasks.py`）、`backend/app/services/ingestion/pipeline.py`、`backend/app/api/connectors.py`、`backend/app/api/knowledge_bases.py`、`backend/app/factory.py`、`frontend/src/types/api.ts`、`frontend/src/api/connectors/index.ts`、`frontend/src/views/knowledge/KnowledgeBase.vue`、`frontend/src/views/knowledge/connectors/ConnectorManagerView.vue`、`tests/`

---

## 1. 模块目标与职责

### 1.1 模块目标
在已完成 Phase 0–5 多知识库隔离入库、混合检索 + Rerank + GraphRAG、Extension-1 ReAct Agent 以及 Extension-2 Auto-Wiki 的基础上，落地 **二期 Extension-3A：外部数据源 Connectors 自动增量同步接入**。使知识库管理员/编辑者能够在受控权限与安全沙箱边界内配置外部数据源连接器（首批落地 `local_dir` 与 `web_crawl`，预留 `s3` 与 `notion` 扩展位），基于 `(connector_id, external_id)` 与内容 SHA-256 自动探测新增、变更与失效文档，并**严格经由 Phase 2 统一入库与删除管道**完成解析、父子切分、Milvus 增量写入、GraphRAG 抽取与 Auto-Wiki 联动维护。

### 1.2 核心职责
1. **标准化连接器与同步任务数据底座（`backend/db/connector_models.py` + Alembic 迁移）**：
   - 新增 `data_source_connector` 与 `connector_sync_job` 两张表，全部强制携带 `knowledge_base_id` 外键（`ON DELETE CASCADE`）与复合索引；
   - 将历史原型 `e83bbe3^` 中缺失外键关联的 `sync_job`、无加密明文 `config_json` 以及裸文本 `cursor` 升级为结构化 `config_json` + 独立密文 `secrets_encrypted` + `cursor_state(JSON)` + 单任务细粒度统计与错误摘要。
2. **只读拉取契约与安全边界防护（`backend/app/services/connectors/`）**：
   - 定义框架无关的 `ConnectorProvider` 协议与标准数据结构 `ConnectorItem(external_id, filename, content, mime_type, metadata, etag, last_modified)`；
   - **`local_dir`**：强制绑定服务端可信沙箱根路径白名单（`Settings.connector_local_allowed_roots`，默认收窄至 `backend/data/connector_sources`），严格拦截 `..` 路径穿越、越界目录与软链接（Symlink）逃逸；
   - **`web_crawl`**：强制执行 URL/DNS/IP 层级 SSRF 校验（拦截内网、回环、链路本地、保留地址、IPv4 映射 IPv6 及云元数据地址），禁用不安全自动重定向并在每次跳转前重验目标 IP，严禁向非同源域名泄露认证凭据；
   - 预留 `s3` / `notion` 注册位，遵循适配器注册表模式，后续可在不改动调度、API 与数据库表结构的前提下平滑接入。
3. **强制复用 Phase 2 统一入库与删除主干道（零旁路原则）**：
   - 严禁恢复 `e83bbe3^` 直调 `populate_source_chunks_from_parsed` 或仅改 `status="deleted"` 的脆弱旁路；
   - 新增/更新/删除全部统一经由 `stage_kb_source`、`run_kb_source_pipeline`（含 `source_lock` 互斥锁、魔数嗅探、`docparser` 解析、父子切分、Milvus 增量写入、GraphRAG 抽取）与 `delete_kb_source`（含 Milvus 向量清理、磁盘资产清理、图谱证据撤回及 `mark_wiki_stale_for_source`）；
   - 在同步批次存在新增/更新/删除变更且 KB 开启 `wiki_auto_sync` 时，异步投递一次 `enqueue_kb_wiki_sync`（不阻塞同步主流程）。
4. **凭据加密脱敏、RBAC 权限隔离、异步调度与前端闭环**：
   - 外部 Secret/Token/Header 凭据使用服务端对称认证加密落库，任何 GET 响应及错误日志严禁回传明文秘钥；
   - 路由统一挂载在 `/api/knowledge-bases/{knowledge_base_id}/connectors/*`，强制 `require_kb_role`（`viewer` 只读配置与任务历史，`owner`/`editor` 可增删改与触发同步）；
   - 支持同步执行（测试/小规模即时验证）与 Celery 异步任务（`sync_connector_task` 注册至 `celery_app.py`），并完成 `KnowledgeBase.vue` 连接器管理界面接入（严格遵循 `vite.config.ts` TDesign 白名单）。

---

## 2. 功能需求及边界

### 2.1 本阶段包含（In Scope）
- **数据库模型与迁移**：
  - `data_source_connector`：连接器定义、非敏感配置、加密凭据、同步游标、调度表达式（预留）与最近一次同步摘要；
  - `connector_sync_job`：强制关联 `knowledge_base_id` 与 `connector_id`，记录触发方式、状态、扫描/新增/更新/跳过/删除/失败计数、游标前后快照及单条目受控错误明细；
  - 新增 Alembic 迁移脚本（基于当前 head `f3a1b9c2d4e5`）并同步更新 `tests/test_migrations.py` 与 `delete_knowledge_base` 级联清理逻辑。
- **连接器安全基座与适配器（`backend/app/services/connectors/`）**：
  - `crypto.py`：基于 `Settings` 密钥的认证对称加密（Encrypt-then-MAC）与掩码脱敏工具，以及更新时的掩码保留/覆盖/清除合并逻辑；
  - `security.py`：`local_dir` 沙箱根路径与防软链逃逸校验、`web_crawl` SSRF（含重定向链重验、IPv4-mapped IPv6 与 `100.64.0.0/10` 等非公网地址拦截）校验；
  - `base.py` & `registry.py`：`ConnectorProvider` 协议、`ConnectorItem`、`ConnectorFetchResult` 与适配器注册表（含 `s3` / `notion` 扩展占位）；
  - `local_dir.py`：`LocalDirConnector`（支持扩展名过滤、递归深度/单次文件数上限、单文件字节上限、隐藏目录过滤）；
  - `web_crawl.py`：`WebCrawlConnector`（受控种子 URL 抓取、同域受限深度爬取、HTML/Markdown/TXT/PDF 内容类型识别、ETag/Last-Modified 游标缓存、注入式离线 `fetcher` 测试接口）；
  - `sync.py` & `tasks.py`：增量同步编排器 `sync_connector`、连接器级非阻塞互斥锁 `connector_lock` 与 Celery 任务 `sync_connector_task`。
- **Phase 2 入库管道最小化兼容扩展**：
  - `backend/app/services/ingestion/pipeline.py` 的 `stage_kb_source` 增加向后兼容的可选参数 `source_type="upload"`、`connector_id=None`、`external_id=None`、`artifact_path=None`、`existing_source=None`，使连接器可合法复用统一入库与锁保护逻辑，同时保留原有手动上传 100% 行为不变。
- **REST API 与 Celery 集成**：
  - `backend/app/api/connectors.py` 挂载到 `backend/app/factory.py`；
  - `backend/app/core/celery_app.py` 注册 `backend.app.services.connectors.tasks`。
- **前端界面与类型契约**：
  - 更新 `frontend/src/types/api.ts` 对齐后端连接器与同步任务模型；
  - 新增 `frontend/src/api/connectors/index.ts` 与 `frontend/src/views/knowledge/connectors/ConnectorManagerView.vue`；
  - 在 `frontend/src/views/knowledge/KnowledgeBase.vue` 启用 `connectors` 标签页（复用既有 `knowledge.tabs.connectors` 国际化键值），核查并确保仅使用 `frontend/vite.config.ts` 白名单内组件与图标。

### 2.2 本阶段边界（Out of Scope）
- **不直接引入重型第三方云存储 SDK 或在线 OAuth 授权流**：`s3` 与 `notion` 仅预留 `ConnectorProvider` 适配器注册位、配置校验骨架与明确扩展说明，待 Extension-3B 按需引入 `boto3` / Notion API 客户端实现。
- **不引入 Celery Beat 常驻定时调度守护进程**：`cron_expr` 字段与配置校验在本阶段落库预留，实际定时巡检投递留待运维调度编排统一启用。
- **不做双向写回**：连接器严格保持**只读单向拉取**，禁止向本地目录或外部网页写入、修改或删除源文件。

---

## 3. 整体实现思路

### 3.1 为什么严禁恢复 `e83bbe3^` 直写 Chunk 的旧逻辑，而必须绕回 `stage_kb_source` + `run_kb_source_pipeline` + `delete_kb_source`？
- **原因（Why）**：历史 `e83bbe3^` 版本的 `sync_connector` 直接调用 `parse_document_bytes` 和 `populate_source_chunks_from_parsed` 后就把 `KnowledgeSource.status` 硬写为 `"ready"`，完全跳过了 `validate_and_sniff` 魔数校验、`source_lock` 并发锁、隔离 Milvus 向量增量写入、GraphRAG 实体关系抽取与 Auto-Wiki 联动；删除失效文件时更是仅把 `row.status` 改为 `"deleted"`，导致 Milvus 残留幽灵向量、图谱残留失效三元组、磁盘资产目录泄漏，且 `wiki_page_evidence` 永远不会标脏。
- **做法（How）**：连接器实现严格止步于“**只读拉取外部字节与元数据 -> 产出 `ConnectorItem`**”。所有后续校验（魔数嗅探与字节上限）、文件暂存、解析切分、Milvus 增量写入、Graph 抽取、Auto-Wiki 标脏及完整删除，全部通过复用 `stage_kb_source`、`run_kb_source_pipeline` 与 `delete_kb_source` 完成，确保上传文档与连接器文档在状态机、检索隔离和三方对账（`reconcile_kb.py`）上完全同构。

### 3.2 为什么需要专门设计 `(connector_id, external_id)` 与 `KnowledgeSource.uq_kb_source_hash` 的碰撞协调策略？
- **原因（Why）**：`KnowledgeSource` 存在知识库级唯一约束 `uq_kb_source_hash(knowledge_base_id, source_sha256)`。如果仅像上传接口那样按 `source_sha256` 查重，当外部文档（同一 `external_id`）内容发生变更（`H1 -> H2`）时，会出现两类核心问题：
  1. 若按新 `H2` 新建一条 `KnowledgeSource` 而未清理旧 `H1` 记录，同一外部文档会在知识库内留下新旧两份并存的脏索引；
  2. 若在未先清理旧记录的情况下发生文件重命名（`a.md -> b.md` 同哈希 `H1`）、双文件互换内容（`a.md: H1->H2, b.md: H2->H1`）或新内容恰与库内另一份手动上传文档哈希 `H2` 相同，直接 `INSERT` 或就地 `UPDATE source_sha256` 都会触发数据库 `IntegrityError`。
- **做法（How）**：设计**“四步确定性对账同步策略”**：
  1. **Step 1 失效删除先行**：先找出 `by_ext` 中不在本次 `seen_ext` 的外部文档，逐一调用 `delete_kb_source` 完整撤回（释放其占用的 `source_sha256` 槽位，同时清理 Milvus/图谱/标脏 Wiki）。这天然消除了“文件改名但内容不变”导致的哈希冲突。
  2. **Step 2 预分类与哈希碰撞预判**：对本次拉取的每个 `ConnectorItem` 计算 `sha256`：
     - 若 `(connector_id, external_id)` 已存在且 `sha256` 未变且 `status == "ready"`（文件名一致）：直接跳过（`skipped_count += 1`）；若 `status == "failed"` 则走原记录重试；
     - 若 `external_id` 已存在且 `sha256` 发生变更（`H1 -> H2`），或 `external_id` 为新增：检查同 KB 内是否存在另一条 `other.source_sha256 == H2` 的记录：
       - 若 `other` 是同连接器内**本轮同样发生内容变更**的兄弟条目（如互换内容 `a.md <-> b.md`），先对其旧 `source_id` 执行旧版清理/重排；
       - 若 `other` 是仍活跃的手动上传文档或其他未变更文档（`other.status != "deleted"`）：遵守 `uq_kb_source_hash` 库级内容去重约束，**若旧 `existing(external_id)` 存在则必须调用 `delete_kb_source` 撤回已过时的旧内容**，随后对当前新内容记录为“库内已存在相同内容去重跳过（`skipped_count += 1`）”，绝不触发 `IntegrityError`。
  3. **Step 3 就地覆盖更新（`existing_source`）与新增入库**：对于需要更新的已有 `existing` 来源，持 `source_lock(session, existing.id)` 通过 `stage_kb_source(..., existing_source=existing, force_reparse=True)` 就地更新 `source_sha256`、`filename`、`artifact_path` 并先执行 `mark_wiki_stale_for_source`、`delete_source_graph`、删旧 `KnowledgeChunk`，再提交进入 `run_kb_source_pipeline`（其中 `index_source_chunks` 会先 `delete_source_vectors` 再写入新子块向量）；对新增来源则新建 `KnowledgeSource(source_type=connector.connector_type, connector_id=connector.id, external_id=item.external_id)` 后走同一流水线。
  4. **Step 4 单条目错误隔离**：单个条目校验失败（如格式不支持、文件过大、魔数不匹配）仅记录到 `job.item_errors` 并递增 `failed_count`，**绝不回滚或中断同批次其他正常文件，也绝不破坏已有未变更的 `KnowledgeSource`**。

### 3.3 为什么采用“非敏感 `config_json` + 独立 Encrypt-then-MAC `secrets_encrypted`”存储凭据，而不直接整包加密或依赖未安装的第三方包？
- **原因（Why）**：
  1. 经核查当前后端运行环境（`pyproject.toml` 与 `.venv`），项目未引入 `cryptography`（Fernet）依赖，且内网/离线交付环境不应因新增重型加密包导致镜像构建失败；而 Python 标准库具备 `hmac`、`hashlib`（SHA-256）与密码学安全随机数 `secrets`。
  2. 将非敏感配置（`path`、`urls`、`max_depth`、`extensions` 等）保留在结构化 `config_json` 中便于前端表单渲染、校验与排查定位，而把所有凭据（`bearer_token`、`headers`、`api_key`、`access_secret` 等）独立抽取序列化为 JSON 后再加密写入 `secrets_encrypted` 列，既能在列表/详情 API 中安全返回可读配置，又能保证任何 SQL 查询、序列化或日志都不会意外泄露秘钥。
- **做法（How）**：
  - 在 `Settings` 新增可选字段 `connector_secret_key: str = ""`（生产可独立配置，未配置时使用域分离 HMAC 从 `settings.jwt_secret_key` 派生主密钥）；
  - 采用标准库实现版本化 **Encrypt-then-MAC** 对称认证加密（`enc:v1:<base64(nonce_16B + mac_32B + ciphertext)>`）：16 字节随机 `nonce` + HMAC-SHA256-CTR 密钥流加密 + 独立 `mac_key` 计算 HMAC-SHA256 校验标签，解密前恒定时间比对 MAC（`hmac.compare_digest`），兼顾机密性与防篡改；
  - API 返回仅提供 `secret_keys` 与 `secrets_masked`（如 `****a1b2`），更新接口遵循明确的“省略/空值保留、显式传新值覆盖、`clear_secrets` 列表清除”契约。

### 3.4 为什么 `local_dir` 必须设置服务级沙箱根白名单，且 `web_crawl` 必须禁用默认重定向自动跟随？
- **原因（Why）**：如果允许任意 `editor` 在 `local_dir` 中填写 `/`、`C:\` 或 `../../backend/.env`，将造成任意本地敏感文件读取并向量化泄露（Arbitrary File Read）；而标准 HTTP 客户端在 `follow_redirects=True` 时，攻击者可通过公网 URL 返回 `302 Location: http://169.254.169.254/latest/meta-data/` 绕过入口 URL 的 SSRF 检查。
- **做法（How）**：
  - `local_dir` 路径必须在服务端解析后落入 `Settings.connector_local_allowed_roots`（默认仅限 `[BACKEND_ROOT / "data" / "connector_sources"]`）内，且遍历过程中跳过所有软链接并二次校验 `.resolve()` 父子关系；
  - `web_crawl` 在发起请求前与**每次手动处理重定向前**均执行 `validate_safe_public_url`（校验协议、禁止内网/回环/CGNAT/云元数据/IPv4-mapped IPv6 地址与 DNS 解析 IP），并在跳转至不同主机名时自动剥离敏感 `Authorization`/`Cookie` 请求头。

---

## 4. 核心执行流程

### 4.1 外部数据源增量同步总流程（`sync_connector`）

```mermaid
flowchart TD
    Start["触发同步 (POST /connectors/{id}/sync\n或 Celery sync_connector_task)"] --> Lock["获取连接器级非阻塞锁\nconnector_lock(connector_id)"]
    Lock -->|"锁被占用"| Busy["返回/抛出 ConnectorBusyError (409)"]
    Lock -->|"成功持锁"| CreateJob["创建 ConnectorSyncJob (status=running)\n记录 cursor_before"]
    CreateJob --> BuildProvider["解密凭据 -> 校验配置与沙箱/SSRF边界\n构造 ConnectorProvider"]
    BuildProvider -->|"配置或安全校验失败"| FailJob["job.status=failed, connector.last_sync_status=failed\n保留已有 KnowledgeSource 不变"]
    BuildProvider -->|"成功"| Fetch["调用 provider.fetch_items(cursor_before)"]
    Fetch -->|"外部网络/源故障"| FailJob
    Fetch -->|"成功获取 items + new_cursor"| Step1["Step 1 失效删除先行:\n对 connector_id 下 external_id not in seen_ext\n调用 delete_kb_source (删向量/图谱/资产/标脏Wiki)"]
    Step1 --> LoopItems["Step 2 遍历每个 ConnectorItem"]
    LoopItems --> Validate["validate_and_sniff 校验魔数/大小 + 计算 sha256"]
    Validate -->|"单条校验失败"| RecordErr["记录 item_errors, failed_count += 1\n继续下一条"]
    Validate -->|"校验通过"| CheckState{"(connector_id, external_id)\n是否已存在?"}
    CheckState -->|"已存在且 sha256 未变且 ready"| Skip["skipped_count += 1"]
    CheckState -->|"已存在且内容变更或曾失败"| CollideCheck{"同 KB 其他 source\n是否已占用新 sha256?"}
    CheckState -->|"不存在"| NewCollideCheck{"同 KB 是否已存在\n相同 sha256?"}
    CollideCheck -->|"是 (活跃去重)"| DeleteOldDedup["delete_kb_source 清理旧内容\nskipped_count += 1"]
    CollideCheck -->|"否"| StageUpd["stage_kb_source(existing_source=src, force_reparse=True)\n更新 hash/标脏Wiki/清图谱切片 -> 提交"]
    NewCollideCheck -->|"是"| Skip
    NewCollideCheck -->|"否"| StageNew["stage_kb_source(source_type, connector_id, external_id)\n新建 KnowledgeSource -> 提交"]
    StageUpd --> Pipe["run_kb_source_pipeline\n(source_lock -> docparser -> 父子切分 -> Milvus -> Graph -> ready)"]
    StageNew --> Pipe
    Pipe -->|"单条入库失败"| MarkFailed["mark_source_failed -> 记录 item_errors, failed_count += 1"]
    Pipe -->|"成功 ready"| CountOK["added_count / updated_count += 1"]
    RecordErr --> LoopItems
    Skip --> LoopItems
    DeleteOldDedup --> LoopItems
    MarkFailed --> LoopItems
    CountOK --> LoopItems
    LoopItems -->|"全部处理完毕"| Finalize["更新 connector.cursor_state / last_sync_*\n更新 job.status (success / partial_failed / failed)"]
    Finalize --> WikiCheck{"变更数 > 0 且\nKB 开启 wiki_auto_sync?"}
    WikiCheck -->|"是"| EnqueueWiki["异步投递 enqueue_kb_wiki_sync(kb_id)\n(异常仅记告警)"]
    WikiCheck -->|"否"| End["释放锁并返回 SyncJob 结果"]
    EnqueueWiki --> End
```

### 4.2 前端掩码凭据管理与异步触发时序

```mermaid
sequenceDiagram
    participant U as "用户 (ConnectorManagerView.vue)"
    participant API as "FastAPI (/knowledge-bases/{kb_id}/connectors)"
    participant Crypto as "SecretCrypto (enc:v1)"
    participant DB as "MySQL (Connector / SyncJob)"
    participant Worker as "Celery Worker (sync_connector_task)"

    U->>API: "GET /connectors (viewer+)"
    API->>DB: "查询连接器列表与最近任务摘要"
    API-->>U: "返回 config + secret_keys + secrets_masked (****尾号)"

    opt "创建或更新连接器 (editor+)"
        U->>API: "POST /connectors 或 PATCH /connectors/{id}\n{config, secrets: {bearer_token: 'new...'}, clear_secrets: []}"
        API->>API: "校验类型/沙箱路径/SSRF & 合并保留旧 secrets"
        API->>Crypto: "encrypt_secrets(merged_secrets)"
        Crypto-->>API: "enc:v1:..."
        API->>DB: "落库 DataSourceConnector"
        API-->>U: "200/201 脱敏连接器详情"
    end

    U->>API: "POST /connectors/{id}/sync?async_process=true (editor+)"
    API->>DB: "预创建 ConnectorSyncJob (status=pending)"
    API->>Worker: "sync_connector_task.delay(kb_id, connector_id, job_id)"
    API-->>U: "202/200 {job_id, status: 'pending'}"
    loop "前端轮询直到终态"
        U->>API: "GET /connectors/{id}/jobs/{job_id}"
        API-->>U: "{status, scanned_count, added_count, updated_count, deleted_count, failed_count, item_errors}"
    end
```

---

## 5. 数据结构与配置设计

> **说明**：本阶段新增 **2 张数据库表** 与 **1 个 Alembic 迁移脚本**（继承当前 head `f3a1b9c2d4e5`）。

### 5.1 数据库表结构设计（`backend/db/connector_models.py`）

1. **`data_source_connector`（数据源连接器配置表）**：
   - `id` (`String(36)` PK)
   - `knowledge_base_id` (`String(36)`, FK `knowledge_base.id` `ON DELETE CASCADE`, index)
   - `connector_type` (`String(32)`, index: `local_dir` | `web_crawl` | 预留 `s3` | `notion`)
   - `name` (`String(120)`)
   - `config_json` (`JSON`, default `dict`)：非敏感结构化配置
   - `secrets_encrypted` (`Text().with_variant(LONGTEXT(), "mysql")`, nullable)：Encrypt-then-MAC 加密后的凭据 JSON 密文
   - `cursor_state` (`JSON`, default `dict`)：增量游标与来源指纹状态（如最近同步时间、URL `etag`/`last_modified` 映射）
   - `cron_expr` (`String(64)`, nullable)：定时同步表达式（预留）
   - `enabled` (`Boolean`, default `True`, server_default `"1"`)
   - `last_sync_at` (`DateTime(timezone=True)`, nullable)
   - `last_sync_status` (`String(24)`, nullable：`pending` | `running` | `success` | `partial_failed` | `failed`)
   - `last_error` (`Text`, nullable)
   - 复合索引：`ix_connector_kb_enabled(knowledge_base_id, enabled)`、`ix_connector_kb_type(knowledge_base_id, connector_type)`

2. **`connector_sync_job`（同步任务与结果记录表）**：
   - `id` (`String(36)` PK)
   - `knowledge_base_id` (`String(36)`, FK `knowledge_base.id` `ON DELETE CASCADE`, index)
   - `connector_id` (`String(36)`, FK `data_source_connector.id` `ON DELETE CASCADE`, index)
   - `trigger_type` (`String(24)`, default `"manual"`, server_default `"manual"`：`manual` | `async` | `scheduled`)
   - `triggered_by` (`String(36)`, nullable)
   - `status` (`String(24)`, default `"pending"`, server_default `"pending"`：`pending` | `running` | `success` | `partial_failed` | `failed`)
   - `scanned_count` (`Integer`, default `0`, server_default `"0"`)
   - `added_count` (`Integer`, default `0`, server_default `"0"`)
   - `updated_count` (`Integer`, default `0`, server_default `"0"`)
   - `skipped_count` (`Integer`, default `0`, server_default `"0"`)
   - `deleted_count` (`Integer`, default `0`, server_default `"0"`)
   - `failed_count` (`Integer`, default `0`, server_default `"0"`)
   - `cursor_before` (`JSON`, nullable)
   - `cursor_after` (`JSON`, nullable)
   - `error_message` (`Text`, nullable)
   - `item_errors` (`JSON`, default `list`)：截断上限 50 条的单文档错误信息列表 `[{"external_id": ..., "filename": ..., "error": ...}]`
   - `started_at` (`DateTime(timezone=True)`, nullable)
   - `finished_at` (`DateTime(timezone=True)`, nullable)
   - 复合索引：`ix_sync_job_kb_conn_created(knowledge_base_id, connector_id, created_at)`

3. **复用 `KnowledgeSource` 既有预留列（不改现有表结构）**：
   - `source_type`：写入 `connector.connector_type`（如 `"local_dir"` / `"web_crawl"`）；
   - `connector_id`：写入 `connector.id`；
   - `external_id`：写入连接器条目规范化唯一标识（`local_dir` 为相对 POSIX 路径，如 `guides/intro.md`；`web_crawl` 为去掉 `#fragment` 的规范化 URL，最大 255 字符，超长时采用规范摘要前缀拼接保证唯一且不超列长）；
   - 保持 `uq_kb_source_hash(knowledge_base_id, source_sha256)` 不变。

### 5.2 各连接器配置 Schema 约定

| 类型 | `config`（非敏感字段） | `secrets`（加密存储字段） |
| --- | --- | --- |
| `local_dir` | `path: str`（相对沙箱根或位于允许根目录内的目录路径）、`extensions: list[str]`（默认常用支持文档扩展名子集，限位于 `SUPPORTED_EXTENSIONS` 内）、`recursive: bool = True`、`max_files: int = 200` | 无（空字典） |
| `web_crawl` | `urls: list[str]`（1..20 个起始 URL）、`allowed_domains: list[str]`（可选白名单域名）、`max_pages: int = 20`（1..100）、`max_depth: int = 1`（0..3）、`timeout_sec: int = 10`（1..30）、`include_patterns: list[str]`、`exclude_patterns: list[str]` | `bearer_token?: str`、`headers?: dict[str, str]`（或 JSON 序列化字符串） |
| `s3`（预留） | `bucket: str`、`prefix: str`、`region: str`、`endpoint_url?: str` | `access_key_id?: str`、`secret_access_key?: str` |
| `notion`（预留） | `database_ids?: list[str]`、`page_ids?: list[str]` | `integration_token?: str` |

### 5.3 `Settings` 配置扩展（`backend/app/config.py`）

新增可选配置项（全部附带安全默认值，不破坏既有 `.env`）：
- `connector_secret_key: str = ""`（专用于连接器凭据加密的主密钥；留空时通过域分离 HMAC 从 `jwt_secret_key` 安全派生）
- `connector_local_allowed_roots: list[str] = []`（允许 `local_dir` 访问的宿主机根目录白名单；为空时自动收窄为 `[str((BACKEND_ROOT / "data" / "connector_sources").resolve())]`）
- `connector_max_items_per_sync: int = Field(default=200, ge=1, le=2000)`
- `connector_web_timeout_sec: int = Field(default=10, ge=1, le=60)`
- `connector_web_max_pages: int = Field(default=50, ge=1, le=500)`

---

## 6. 核心类、函数及接口设计

### 6.1 凭据加密与脱敏（`backend/app/services/connectors/crypto.py`）
- `encrypt_secrets(secrets: Mapping[str, Any], *, settings: Settings) -> str | None`：空字典返回 `None`，非空 JSON 序列化后以 `enc:v1:<b64>` Encrypt-then-MAC 加密返回；
- `decrypt_secrets(token: str | None, *, settings: Settings) -> dict[str, Any]`：空值返回 `{}`；校验版本前缀与 HMAC 标签（失败抛出 `ConnectorCryptoError`）；
- `mask_secrets(secrets: Mapping[str, Any]) -> dict[str, str]`：统一脱敏规则（长度 `<= 4` 返回 `"****"`，长度 `> 4` 返回 `"****" + value[-4:]`；嵌套字典如 `headers` 逐键脱敏）；
- `merge_secrets_update(existing: Mapping[str, Any], incoming: Mapping[str, Any] | None, *, clear_keys: Sequence[str] = ()) -> dict[str, Any]`：
  - `incoming is None` 时原样保留 `existing`（仅应用 `clear_keys` 移除）；
  - `incoming[k]` 为 `None` 时删除该键；为空字符串 `""` 或等于旧值掩码占位时保留既有值；非空明文新值则覆盖更新；最后再移除 `clear_keys`。

### 6.2 沙箱路径与 SSRF 安全守卫（`backend/app/services/connectors/security.py`）
- `resolve_allowed_local_roots(settings: Settings) -> list[Path]`：将配置列表或默认 `BACKEND_ROOT / "data" / "connector_sources"` 解析为规范绝对路径列表；
- `validate_local_dir_path(raw_path: str, *, settings: Settings) -> Path`：
  - 拒绝空路径、含 `\x00` 或显式 `..` 越界片段；
  - 若传入相对路径，默认相对于首个允许根目录解析；若传入绝对路径，要求其 `resolve()` 后必须满足 `target == root or root in target.parents`；不存在或非目录抛出 `ConnectorSecurityError`；
- `validate_safe_public_url(url: str, *, allowed_domains: Sequence[str] = (), resolve_dns: bool = True) -> str`：
  - 仅放行 `http` / `https` 且含合法主机名（拒绝 `localhost`、`.local`、`.internal` 及嵌入式凭据 `user:pass@host`）；
  - 拒绝内网、回环、链路本地、多播、保留、未指定地址、CGNAT `100.64.0.0/10`、云元数据 `169.254.169.254` 及 IPv4-mapped IPv6 内网地址；
  - 启用 `resolve_dns=True` 时对 `socket.getaddrinfo` 返回的全部解析 IP 执行同一非公网拦截。

### 6.3 只读连接器协议与内置适配器（`base.py` / `local_dir.py` / `web_crawl.py` / `registry.py`）
- `ConnectorItem`（`frozen=True` dataclass）：`external_id: str`、`filename: str`、`content: bytes`、`mime_type: str = "application/octet-stream"`、`metadata: dict[str, Any]`、`etag: str | None = None`、`last_modified: str | None = None`；
- `ConnectorFetchResult`（dataclass）：`items: list[ConnectorItem]`、`new_cursor: dict[str, Any]`、`scanned_count: int`、`skipped_unchanged_ids: set[str]`（用于支持 304 Not Modified 时避免误删未变更网页！）；
- `ConnectorProvider(Protocol)`：
  - `connector_type: str`
  - `validate_config(config: Mapping[str, Any], secrets: Mapping[str, Any], *, settings: Settings) -> dict[str, Any]`
  - `fetch_items(self, *, cursor: Mapping[str, Any] | None = None) -> ConnectorFetchResult`
- `LocalDirConnector`：安全遍历允许根下的目标目录，跳过软链接与隐藏目录，按扩展名/文件大小/数量上限读取字节并生成相对 POSIX 路径 `external_id`；
- `WebCrawlConnector`：支持可注入 `fetcher`（离线测试）与受控 `urllib.request`（禁用自动重定向 + 逐跳 SSRF 验证 + 同源/白名单限域 BFS + ETag/Last-Modified 条件请求 `304` 标记入 `skipped_unchanged_ids`）；
- `get_connector_provider(connector, *, settings, ...)`：按 `connector_type` 分发构造实例；对 `s3` / `notion` 返回受控未启用提示（`ConnectorUnsupportedError`，接口返回 `501` 或 `400` 清晰说明预留状态）。

### 6.4 增量同步编排与异步任务（`sync.py` & `tasks.py`）
- `connector_lock(session: Session, connector_id: str)`：复用 MySQL `GET_LOCK` / 单测进程锁模式，防止同一连接器并发重入同步；
- `sync_connector(session: Session, *, connector: DataSourceConnector, provider: ConnectorProvider, settings: Settings, trigger_type: str = "manual", triggered_by: str | None = None, existing_job: ConnectorSyncJob | None = None) -> ConnectorSyncJob`：
  - 注意：`skipped_unchanged_ids`（例如网页返回 `304 Not Modified`）视为“仍然存活的已知来源”，纳入 `seen_ext`，绝不会在 Step 1 中被误删；
  - 对每个待新增/变更/恢复的条目独立 `try/except`，调用 `stage_kb_source` + `session.commit()` + `run_kb_source_pipeline` + `session.commit()`，确保单条解析/入库失败被精准隔离在单条 `KnowledgeSource` 与 `job.item_errors` 中；
- `sync_connector_task(knowledge_base_id: str, connector_id: str, job_id: str)`：Celery `@shared_task(bind=True, max_retries=1)`，并在 `backend/app/core/celery_app.py` 注册。

### 6.5 REST API 路由设计（`backend/app/api/connectors.py`）
统一挂载前缀 `/api/knowledge-bases/{knowledge_base_id}/connectors`：
- 读接口（`require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)`）：
  - `GET ""`：分页/列出当前 KB 所有连接器（返回脱敏配置、`secret_keys`、`secrets_masked` 与最近一次同步状态）；
  - `GET "/{connector_id}"`：连接器详情（严格脱敏）；
  - `GET "/{connector_id}/jobs"`：同步任务历史列表；
  - `GET "/{connector_id}/jobs/{job_id}"`：单次同步任务详情（含 `item_errors`）；
- 写与同步接口（`require_kb_role(KbRole.owner, KbRole.editor)`）：
  - `POST ""`：新建连接器（校验类型、沙箱路径/SSRF，加密保存 `secrets`）；
  - `PATCH "/{connector_id}"`：更新名称、启用状态、`config`、`cron_expr` 与掩码策略合并 `secrets`；
  - `DELETE "/{connector_id}"`：删除连接器（可选参数 `delete_sources: bool = False`，默认为 `False` 仅解绑并将已同步来源置为普通来源或保留，传 `true` 时逐一调用 `delete_kb_source` 级联撤回关联来源）；
  - `POST "/{connector_id}/sync"`（查询参数 `async_process: bool = False`）：校验 `connector.enabled == True`，同步执行或预创建 `ConnectorSyncJob` 并投递 `sync_connector_task`。

---

## 7. 与其他模块的交互方式

1. **与 Phase 2 统一入库与删除管道（`ingestion/pipeline.py` & `kb_pipeline.py`）**：
   - 仅在 `stage_kb_source` 增加向后兼容的可选参数（`source_type`、`connector_id`、`external_id`、`artifact_path`、`existing_source`），原有 `/sources/upload` 调用路径行为 100% 不变；
   - 连接器更新、新增、删除全部经由 `stage_kb_source`、`run_kb_source_pipeline` 与 `delete_kb_source`，共享 `source_lock` 互斥锁，杜绝手工上传重解析与后台连接器同步并发修改同一 `KnowledgeSource`。
2. **与 Phase 4 GraphRAG & Extension-2 Auto-Wiki**：
   - 更新或删除外部文档时，`stage_kb_source(..., force_reparse=True)` 与 `delete_kb_source` 自动触发 `delete_source_graph` 与 `mark_wiki_stale_for_source(..., purge_evidence=True)`；
   - 同步批次实际发生文档变动且 KB 开启 `wiki_auto_sync` 时，在任务结束时单次异步调用 `enqueue_kb_wiki_sync(knowledge_base_id)`。
3. **与 KnowledgeBase 级联删除（`knowledge_bases.py`）**：
   - 在 `delete_knowledge_base` 中补充检测并显式清理 `ConnectorSyncJob` 与 `DataSourceConnector`，确保在 SQLite 与 MySQL 环境下删除 KB 均为零残留；若连接器当前正在持锁同步（`ConnectorBusyError`），返回 `409 Conflict` 阻止并发破坏。
4. **与 Phase 5 对账运维（`reconcile.py`）**：
   - 连接器入库的来源均遵循 `kb_asset_dir/{kb_id}/{source_id}/raw{ext}` 与标准 `KnowledgeSource.status` 状态机，无需修改 `reconcile_kb.py` 即可被三方对账脚本原生覆盖。

---

## 8. 异常处理与边界情况

| 异常场景 | 处理策略 |
| --- | --- |
| `local_dir` 传入 `..`、绝对越界路径或目录内含软链接指向沙箱外 | 创建/更新校验与运行期遍历双重拦截，拒绝创建并返回 `400`/`422`，运行时跳过软链并记录安全告警 |
| `web_crawl` 种子 URL 或重定向目标指向 `127.0.0.1`、`10.0.0.0/8`、`169.254.169.254`、IPv6 `::1` 等 | `validate_safe_public_url` 在配置期与每次请求/重定向跳转前拦截，返回 `400` 或记录 `ConnectorSecurityError` 到 `job.error_message` |
| 外部网站限流（429）、超时、5xx 或本地目录暂时不可达 | 捕获为单次 `ConnectorSyncJob(status="failed")`，记录 `last_error`，**已有 `KnowledgeSource`、向量与图谱保持完好不被清空** |
| 外部文档更新内容后恰与库内另一文档 SHA-256 相同 | 删除旧 `external_id` 对应已失效来源（释放旧向量/图谱/标脏 Wiki），新内容按库级去重规则安全跳过，绝不抛 `IntegrityError` |
| 同一连接器被重复触发并发同步 | `connector_lock` 立即捕获并返回 `409 Conflict`（API）或安全跳过（Celery） |
| 批量同步中部分文档损坏或格式不支持 | 单条记入 `item_errors` 并标注 `failed_count += 1`，其余合法文档正常入库，任务最终状态标记为 `partial_failed` |
| Celery Broker 不可用（`async_process=true`） | 将预创建的 `ConnectorSyncJob` 标记为 `failed`，返回 `503 Service Unavailable`，提示稍后重试 |
| `viewer` 角色或跨租户成员访问连接器写接口 | `require_kb_role` 统一返回 `403`；任何 GET 接口绝不输出加密前明文 Secret |

---

## 9. 测试方案及验收标准

### 9.1 自动化测试清单（Zero-network，100% 离线 Mock）
1. **Alembic 迁移验证（更新 `tests/test_migrations.py`）**：
   - 验证 `upgrade head` 创建 `data_source_connector` 与 `connector_sync_job` 表及其外键/索引，并验证 `downgrade f3a1b9c2d4e5` 再 `upgrade head` 幂等可逆。
2. **`tests/test_connectors_security_and_sync.py`（新增单元测试）**：
   - **Secret 加密与掩码**：验证 Encrypt-then-MAC 加解密往返、密文篡改拒绝、掩码生成与省略/覆盖/清除合并契约；
   - **`local_dir` 沙箱安全与增量同步**：验证 `..` 穿越与软链逃逸被拦截；构造临时允许目录验证首次全量新增 -> 修改文件内容触发重新切分/更新哈希/Graph 撤回/Wiki 标脏 -> 文件改名（同哈希）不碰撞 -> 文件内容与现有文档碰撞去重 -> 删除文件调用 `delete_kb_source` 全链路清理；
   - **`web_crawl` SSRF 防护与离线抓取**：使用注入 `fetcher` 验证内网/回环/云元数据/302 跳转内网重定向全拦截、ETag/304 跳过不被误删、多页受限深度爬取与单条目错误隔离；
   - **连接器互斥锁与失败隔离**：验证并发 `connector_lock` 冲突，以及同步期间外部源报错不破坏既有 `ready` 来源。
3. **`tests/test_connectors_api_e2e.py`（新增端到端 API 集成测试）**：
   - 验证 `/api/knowledge-bases/{kb_id}/connectors/*` 全矩阵 RBAC（`viewer` 只读、`editor`/`owner` 可增删改与同步、跨租户/非成员 `403`）；
   - 验证 `POST`/`GET`/`PATCH` 凭据严格脱敏（响应体与日志中均无明文 Secret）及掩码保留更新；
   - 验证同步触发与 Celery 异步模式（Mock `.delay` 执行 `sync_connector_task`），端到端验证连接器入库后可执行混合检索、图谱查询与 Wiki 联动标脏；
   - 验证 `delete_knowledge_base` 清理连接器与任务记录零残留。
4. **前端构建验证**：
   - 运行 `cd frontend && npm run build`（`vue-tsc -b && vite build`），确保新增 `ConnectorManagerView.vue`、`api/connectors/index.ts` 与 `KnowledgeBase.vue` 无 TypeScript 错误且未引入未注册的 TDesign 组件/图标。

### 9.2 全栈质量门禁
- `.venv\Scripts\python.exe -m pytest --cov --cov-report=term-missing`：全部通过且覆盖率 `>= 80%`；
- `.venv\Scripts\ruff.exe check .`：0 错误；
- `.venv\Scripts\pyrefly.exe check`：0 错误；
- `Set-Location frontend; npm run build`：0 错误通过。

---

## 10. 后续扩展方向

1. **Extension-3B（云存储与协同平台适配器）**：基于已预留的 `ConnectorProvider` 注册表接入 `s3`（`boto3` 增量 `ListObjectsV2` + `ETag`）与 `notion`（Notion API `last_edited_time` 游标增量拉取）。
2. **定时巡检调度（Celery Beat / Cron Scheduler）**：启用 `DataSourceConnector.cron_expr` 周期扫描并投递 `sync_connector_task(trigger_type="scheduled")`。
3. **Extension-3C（MCP Server & IM Channels）**：复用 Phase 3/4 只读限权检索工具与本阶段沉淀的外部数据源内容，打通外部协议服务与消息渠道问答入口。
