# Phase 5 模块开发设计文档：系统级验收、对账运维、部署冒烟与扩展预留验证

> **状态**：已完成并验证（67 项测试通过 / 82.79% 覆盖率 / `ruff` & `pyrefly` 零错误 / `vue-tsc -b && vite build` 通过）  
> **所属阶段**：Phase 5  
> **涉及核心路径**：`backend/app/services/reconcile.py`、`backend/scripts/reconcile_kb.py`、`backend/scripts/smoke_e2e.py`、`backend/app/services/isolated_milvus.py`、`backend/app/core/observability.py`、`backend/app/services/qa/llm_adapter.py`、`backend/app/core/health.py`、`backend/Dockerfile`、`backend/.env.example`、`docker-compose.yml`、`frontend/vite.config.ts`、`frontend/src/utils/chatMarkdownRenderer.ts`、`tests/`、`docs/02-模块开发设计/06-二期扩展接入规范.md`

---

## 1. 模块目标与职责

### 1.1 模块目标
在 Phase 1–4 已完成独立解析（`docparser`）、多知识库增量入库、混合检索 + Rerank + 流式 RAG 问答、以及 GraphRAG 构建与融合检索的基础上，完成全平台上线前的**系统级集成验收、跨存储一致性对账与安全修复、前端构建排查优化、Docker Compose 容器化全链路冒烟验证**，并沉淀可落地的**二期扩展接入规范**，确保项目达到生产可交付基线。

### 1.2 核心职责
1. **三方数据一致性对账与安全清理脚本（`backend/scripts/reconcile_kb.py`）**：
   - 核查 **MySQL**（`KnowledgeBase` / `KnowledgeSource` / `KnowledgeChunk` / `KgEntity` / `KgRelation` / `KgEntityEvidence` / `KgRelationEvidence`）、**本地资产目录**（`kb_asset_dir`）与 **隔离 Milvus 向量库**（`isolated_milvus_collection`）三方一致性；
   - 默认以只读 `--dry-run` 模式输出结构化巡检报告（支持 `--json`），显式传入 `--repair`（可配合 `--kb-id` 与 `--stale-minutes`）时安全清理孤立向量、孤立图谱节点/边/证据、孤立磁盘目录，并将长期卡死在中间态的来源收敛标记为 `failed`。
2. **可观测性指标接线与系统级集成验收测试（`tests/`）**：
   - 将 `backend/app/core/observability.py` 中已预留但未接线的 `LLM_CALLS_TOTAL` 与 `LLM_CALL_DURATION` 接入 `LangChainLLMProvider`；
   - 补齐系统级集成验收测试：多租户/跨库 RBAC 越权全矩阵拦截、单文档并发锁互斥冲突、大文档分块与双轨预算上限、`GET /health/live` / `/health/ready` / `/health/dependencies` 与 `/metrics` 指标采集验证、`reconcile_kb` 对账与修复闭环；
   - 达成质量门禁：`pytest --cov` 覆盖率 `>= 80%`（`pyproject.toml` `fail_under = 80`）、`ruff check .` 零错误、`pyrefly check` 零错误。
3. **前端构建耗时排查与打包优化（`frontend/`）**：
   - 排查并解决 Phase 3/4 遗留的 `vite build` 打包耗时过长或阻塞问题：核查未直接使用的重型依赖 `mermaid`、`highlight.js` 全量 ~190+ 语种引入与无 `manualChunks` 导致的单包体积膨胀；
   - 通过 `vite.config.ts` 合理拆包（`manualChunks` 分离 `vue-vendor` / `tdesign-vendor` / `markdown-vendor`）及 `highlight.js` 常用语种按需注册，确保 `vue-tsc -b && vite build` 稳定快速通过。
4. **Docker Compose 部署完善与全链路冒烟（`docker-compose.yml` / `backend/.env.example` / `backend/scripts/smoke_e2e.py`）**：
   - 补全 `backend/.env.example` 中隔离 Milvus（`ISOLATED_MILVUS_URI`、`ISOLATED_MILVUS_COLLECTION`）与 `DOCREADER_ENGINE` 等 Phase 1–4 新增核心配置；
   - 优化 `docker-compose.yml`（补齐 `milvus` / `api` / `worker` 健康检查、容器内服务发现环境变量覆盖、`Dockerfile` 或预构建支持及可选 `frontend` / `docreader` Profile），编写可执行的全链路冒烟脚本 `smoke_e2e.py` 与验收清单。
5. **二期扩展接入规范与预留边界验证**：
   - 核查 `ports.py`、`EvidenceBundle`、`chat.py`（`agent_mode == "react"` 占位）、`KnowledgeSource` 外部连接器字段与 Git 历史中 Phase 0 移出的外围模块（注：经核查当前工作区根目录无物理 `archive/` 目录，原外围模块完整源码留存于 `e83bbe3^` 之前的 Git 历史中），产出《[06-二期扩展接入规范](./06-二期扩展接入规范.md)》，并通过自动化测试锁定现有占位边界不被破坏。

---

## 2. 功能需求及边界

### 2.1 本阶段包含（In Scope）
- **对账与运维能力**：
  - `IsolatedMilvusBackend` 补充只读分批扫描（`iter_records`）与按主键集合清理（`delete_by_ids`）方法；
  - 新增 `backend/scripts/reconcile_kb.py`，覆盖 5 类一致性异常检测与安全修复；
  - 对应离线单元测试 `tests/test_reconcile_kb.py`（覆盖 `--dry-run` 零副作用与 `--repair` 精准修复）。
- **系统级集成测试与可观测性接线**：
  - `LangChainLLMProvider.generate` / `stream` 记录 `LLM_CALLS_TOTAL` 与 `LLM_CALL_DURATION`（出错时标 `status="error"`，成功标 `status="ok"`，不记录敏感 Prompt/Key）；
  - 新增 `tests/test_system_acceptance.py`，验证跨租户与跨角色越权矩阵、大文档（如 10 万字级或百段级）分块与双轨预算上限、`agent_mode == "react"` 受控边界、`/health/*` 与 `/metrics` 输出、并发上传/删除锁互斥。
- **前端构建优化与验证**：
  - 优化 `frontend/vite.config.ts`（配置 `manualChunks`）与 `frontend/src/utils/chatMarkdownRenderer.ts`（`highlight.js/lib/core` 注册主流技术文档语言 + 未知语言安全回退，避免打入 190+ 冷门语言高亮表）；
  - 核查 `frontend/package.json` 中未被前端代码引用的 `mermaid` 依赖处置方式（按需动态加载或移除冗余依赖）；
  - 完成 `vue-tsc -b && vite build` 实测并记录产物 chunk 大小与耗时。
- **Docker Compose 与全链路冒烟**：
  - 更新 `backend/.env.example` 与 `docker-compose.yml`（增加 `Dockerfile` 以避免每次容器启动重新 `pip install uv && uv sync`）；
  - 新增 `backend/scripts/smoke_e2e.py`（支持针对运行中的服务执行：健康检查 → 登录 → 建库 → 上传文档 → 检索 → 图谱查询 → 流式对话 → 删除清理闭环）。
- **二期扩展规范文档**：
  - 产出 `docs/02-模块开发设计/06-二期扩展接入规范.md`，覆盖 ReAct 原生 Tool Calling Agent、Auto-Wiki、外部 Connectors/Channels/MCP。

### 2.2 本阶段边界（Out of Scope）
- **不实现二期扩展业务功能本身**：不在本阶段恢复/编码 ReAct 多步工具调用、Auto-Wiki 生成或飞书/Notion 连接器，仅完成接入规范文档与现有预留边界（`agent_mode == "react"` 提示、SQL 字段、Ports 协议）验证。
- **不做数据库表结构变更与 Alembic 新迁移**：Phase 5 不新增表或修改列，保持现有 3 个 Alembic 迁移版本（至 `eb7b23a1319c`）稳定不变。
- **不将外网付费 API 作为 CI 必需依赖**：全部自动化测试（`pytest --cov`）仍基于内存 SQLite + Fake/Mock 运行，真实 MySQL/Milvus/Redis/LLM 联调通过 Docker Compose 冒烟脚本手动/独立触发。

---

## 3. 整体实现思路

1. **为什么对账脚本必须严格区分 `--dry-run` 与 `--repair`，且清理顺序遵循“先指针/后实体、先向量/后状态”？**
   - 运维脚本直接面向生产数据库、磁盘与向量库，如果默认直接删除，在并发入库窗口期极易误删“刚写入 DB 但还未刷入 Milvus”或“刚写入磁盘但事务尚未提交”的数据。
   - 因此设计原则为：
     1. **默认 `--dry-run`**：仅只读扫描并统计 5 类异常条目（孤立向量、过期代数向量、孤立图谱证据/节点/边、孤立磁盘目录、超时卡死来源），输出结构化报告与退出码；
     2. **`--repair` 保护窗口**：仅处理符合明确孤立条件的记录（例如磁盘目录对应的 `source_id` 在 DB 中完全不存在；Milvus 向量对应的 `source_id` 在 DB 中不存在、状态为 `deleted`，或 `generation != kb.active_generation` 且 `kb` 未处于重建期；中间态卡死需超过 `--stale-minutes` 默认 60 分钟阈值且排除正在持有 `source_lock` 的活跃任务）。
     3. **分批安全删除**：Milvus 按 `id` 批次（默认每批 200 条）调用 `delete_by_ids`；图谱先清理无效 `kg_*_evidence` 再清理无支撑边，最后清理无支撑且无边的孤立节点；磁盘目录严格执行 `.resolve()` 路径边界校验（`resolved_root in target.parents`）后再 `shutil.rmtree`。

2. **为什么要在 `IsolatedMilvusBackend` 增加 `iter_records` 而不在脚本里直接调用私有 `self._client`？**
   - 直接访问 `backend._client.query(...)` 会破坏封装，导致对账逻辑无法用 `FakeVectorStore` 在 `pytest` 中离线验证，也违背面向 `ports.py` 抽象的架构原则。
   - 在 `IsolatedMilvusBackend` 暴露受控的 `iter_records(*, knowledge_base_id=None, batch_size=200) -> Iterator[dict]` 与 `delete_by_ids(*, ids: Sequence[str]) -> int`，脚本层（`reconcile_kb.py`）只需依赖这两个方法，既能操作真实 Milvus 2.5+（使用 `query_iterator` 或 `query(offset/limit)`），也能在单测中通过轻量 Fake 100% 覆盖全部对账与修复分支。

3. **为什么 `vite build` 会耗时过长/阻塞，以及本次实测根因与修复方案？**
   - 经逐层探测定位，前端构建阻塞由以下因素叠加导致：
     1. `tdesign-icons-vue-next/esm/index.js` 入口急加载全量 `icons` 映射（含 2,360+ 个导出、7,074 个独立文件）；
     2. `main.ts` 全量导入 `tdesign-vue-next/es/index.mjs`，拖入未使用的 75% 重型组件及海量 `lodash-es`（647 个文件）散文件，导致 Rollup 图解析在 Windows 下长时间停滞；
     3. `chatMarkdownRenderer.ts` 全量 `import hljs from "highlight.js"`（~190+ 种语言）且 `vite.config.ts` 未配置 `manualChunks`。
   - **最终修复**：在 `frontend/vite.config.ts` 增加 `tdesignSlimPlugin()`（仅注册实际使用的 25 个 TDesign 组件与 `DialogPlugin`/`MessagePlugin`，保持 `vue-tsc` 类型无侵入）、`tdesignIconsTreeshake()`（仅保留被导入的 63 个图标符号与 SVG Sprite `Icon`）及 `manualChunks` 拆包；在 `chatMarkdownRenderer.ts` 改为 `highlight.js/lib/core` 按需注册 15 种高频技术语言。实测 `vue-tsc -b && vite build` 在 `1m 55s` 内稳定构建通过（1,241 个模块，`tdesign-vendor` 338.79 kB / gzip 94.28 kB）。

4. **为什么 Docker Compose 需要独立 `Dockerfile` 并修正环境变量？**
   - 现行 `docker-compose.yml` 对 `api` 和 `worker` 都使用 `python:3.11-slim` 并在每次 `command` 启动时现场 `pip install uv && uv sync --locked`，不仅每次重启耗费数分钟拉取依赖，且一旦宿主机网络波动或容器只读挂载就会启动失败。
   - 在 `backend/Dockerfile` 预构建镜像缓存 Python 依赖，同时在 `docker-compose.yml` 为 `milvus`、`api`、`worker` 补齐健康检查与服务名环境变量注入（覆盖本地 `.env` 中的 `127.0.0.1` / `localhost` 为 `mysql`、`redis`、`http://milvus:19530`），才能实现真正可靠的“一键启动 + 自动迁移 + 冒烟通过”。

---

## 4. 核心执行流程

### 4.1 三方一致性对账与修复流程（`reconcile_kb.py`）

```mermaid
flowchart TD
    Start["CLI 启动: python -m backend.scripts.reconcile_kb\n(--dry-run | --repair, --kb-id, --stale-minutes)"] --> LoadDB["加载 MySQL 权威快照:\nKnowledgeBase, KnowledgeSource, KnowledgeChunk"]
    LoadDB --> C1["1. 扫描孤立/过期向量\n(调用 backend.iter_records 对比 DB ready 来源与 active_generation)"]
    C1 --> C2["2. 扫描图谱一致性\n(无效 chunk/source 证据 -> 无证据边 -> 无证据且无边孤立实体)"]
    C2 --> C3["3. 扫描本地资产目录\n(遍历 kb_asset_dir/{kb_id}/{source_id} 对比 DB)"]
    C3 --> C4["4. 扫描卡死状态来源\n(status in pending/parsing/indexing/deleting\n或 graph_status==building 且 updated_at 超阈值)"]
    C4 --> Report["生成结构化对账报告\n(counts + samples + summary)"]
    Report --> Mode{"是否为 --repair?"}
    Mode -- "否 (--dry-run)" --> PrintDry["打印巡检报告\n(存在异常且指定 --strict 时退出码=2)"]
    Mode -- "是 (--repair)" --> Repair["按安全顺序执行修复:\n1) Milvus 分批 delete_by_ids\n2) 图谱清理无效证据/孤立边/孤立实体\n3) 路径校验后删除孤立磁盘目录\n4) 尝试非阻塞 source_lock 后重置卡死来源"]
    Repair --> Commit["提交 DB 事务并输出修复前后对照报告"]
```

### 4.2 Docker Compose 一键启动与全链路冒烟时序（`smoke_e2e.py`）

```mermaid
sequenceDiagram
    participant Op as 运维 / 开发者
    participant DC as Docker Compose (MySQL+Redis+Milvus+API+Worker)
    participant S as smoke_e2e.py

    Op->>DC: docker compose up -d --build
    DC->>DC: MySQL/Redis/Milvus 健康就绪 -> API 执行 alembic upgrade head -> Worker 启动
    Op->>S: python -m backend.scripts.smoke_e2e --base-url http://127.0.0.1:8000
    S->>DC: GET /health/live & /health/ready & /metrics
    S->>DC: POST /api/auth/token (获取管理员/上传者 JWT)
    S->>DC: GET /health/dependencies (确认 database/broker/vector_store/worker 全 up)
    S->>DC: POST /api/knowledge-bases (创建临时冒烟库, 开启 graph_enabled)
    S->>DC: POST /sources/upload?async_process=true -> 轮询 GET /sources/{id} 直至 ready
    S->>DC: GET /search?mode=hybrid&expand_parents=true & GET /graph
    S->>DC: POST /api/chat/sessions & POST /messages (验证 SSE citation/token/done)
    S->>DC: DELETE /sources/{id} & DELETE /knowledge-bases/{id}
    S->>Op: 输出全链路耗时与通过报告 (零残留)
```

---

## 5. 数据结构与配置设计

> **说明**：Phase 5 **不新增数据库表或修改数据库列**，仅定义内存巡检报告数据结构与环境变量配置契约。

### 5.1 对账报告数据结构（`backend/scripts/reconcile_kb.py`）

| 结构/字段 | 类型 | 说明 |
| --- | --- | --- |
| `ReconcileReport.checked_at` | `str` | ISO-8601 UTC 巡检时间戳 |
| `ReconcileReport.mode` | `Literal["dry_run", "repair"]` | 本次执行模式 |
| `ReconcileReport.scope_kb_id` | `str \| None` | 限定知识库 ID，为空代表全库扫描 |
| `ReconcileReport.vectors` | `dict` | `scanned`、`orphan_ids`（来源不存在/非就绪）、`stale_generation_ids`（代数不匹配）、`deleted_count` |
| `ReconcileReport.graph` | `dict` | `orphan_entity_evidences`、`orphan_relation_evidences`、`orphan_relations`、`orphan_entities`、`deleted_*` |
| `ReconcileReport.assets` | `dict` | `scanned_dirs`、`orphan_kb_dirs`、`orphan_source_dirs`、`deleted_dirs` |
| `ReconcileReport.stale_sources` | `dict` | `stuck_source_ids`、`stuck_graph_source_ids`、`marked_failed_count` |
| `ReconcileReport.total_issues` | `int` | 发现的全部不一致/异常项总数 |

### 5.2 `backend/.env.example` 补齐项与 `docker-compose.yml` 环境变量覆盖

`backend/.env.example` 需补齐以下已存在于 `Settings` 中但缺失示例的键：
- `ISOLATED_MILVUS_URI=http://localhost:19530`
- `ISOLATED_MILVUS_COLLECTION=kb_isolated_chunks`
- `DOCREADER_ENGINE=local`（或 `auto`，容器可选连接 `docreader`）
- `DOCREADER_ADDRESS=`
- `KB_ASSET_DIR=data/kb_assets`
- `KB_DEFAULT_GRAPH_ENABLED=false`
- `RERANK_ENABLED=false`
- `OTEL_ENABLED=false`

`docker-compose.yml` 中 `api` 与 `worker` 通过 `environment:` 覆盖服务间容器内地址（保留 `env_file: backend/.env` 读取密钥）：
- `DATABASE_URL=mysql+pymysql://root:${MYSQL_ROOT_PASSWORD:-changeme}@mysql:3306/gov_rag?charset=utf8mb4`
- `CELERY_BROKER_URL=redis://redis:6379/0`
- `CELERY_RESULT_BACKEND=redis://redis:6379/1`
- `MILVUS_URI=http://milvus:19530`
- `ISOLATED_MILVUS_URI=http://milvus:19530`
- `ISOLATED_MILVUS_COLLECTION=${ISOLATED_MILVUS_COLLECTION:-kb_isolated_chunks}`

---

## 6. 核心类、函数及接口设计

### 6.1 `IsolatedMilvusBackend` 对账扩展方法（`backend/app/services/isolated_milvus.py`）
- `iter_records(self, *, knowledge_base_id: str | None = None, batch_size: int = 200) -> Iterator[dict]`：
  - 若集合不存在直接返回空迭代器；
  - 调用 `self._client.query_iterator(...)`（若 pymilvus 客户端或 Fake 不支持则回退 `query` + `filter` 分页），按批产出包含 `id`、`knowledge_base_id`、`embedding_model_id`、`generation`、`source_id`、`chunk_id` 的只读字典，避免一次性全量加载 OOM。
- `delete_by_ids(self, *, ids: Sequence[str], batch_size: int = 200) -> int`：
  - 若集合不存在返回 `0`；
  - 将 `ids` 去重后按 `batch_size` 分片调用 `self._client.delete(collection_name=self.collection_name, ids=batch)`，返回请求清理条数。

### 6.2 对账与修复服务（`backend/scripts/reconcile_kb.py`）
为保证脚本逻辑可被 `pytest` 100% 单元测试，将核心对账函数与 CLI 入口解耦（或抽取可导入函数 `run_reconciliation(...)`）：
- `reconcile_vectors(session, vector_store, *, kb_id=None, repair=False) -> dict`：
  - 加载目标 KB 的 `{kb.id: (kb.active_generation, kb.embedding_model_id)}` 及全部非 `deleted` 的 `KnowledgeSource.id`（细分 `ready` 与在途来源，注意：**处于 `pending/parsing/chunked/indexing` 的活跃来源若已有部分写入不做孤立清理，只有 `source_id` 不存在、已 `deleted`，或 `chunk_id` 不存在于 `knowledge_chunk` 且来源已 `ready/failed` 的记录才判为孤立**；`generation != active_generation` 判为过期代数向量）。
- `reconcile_graph(session, *, kb_id=None, repair=False) -> dict`：
  - 检查 `kg_entity_evidence` / `kg_relation_evidence` 中指向不存在 `knowledge_source` 或 `knowledge_chunk` 的孤立证据行；
  - 检查无任何 `kg_relation_evidence` 支撑（且 `source_chunk_id` 缺失或失效）的孤立 `KgRelation`；
  - 检查既无 `kg_entity_evidence` 支撑、又无任何 `KgRelation` 关联的孤立 `KgEntity`；
  - `--repair` 模式下按“孤立证据 → 孤立关系 → 孤立实体”顺序安全删除。
- `reconcile_assets(session, *, asset_root: Path, kb_id=None, repair=False) -> dict`：
  - 扫描 `asset_root` 下一级目录（`kb_id`）和二级目录（`source_id`），与 DB 中 `KnowledgeBase` / `KnowledgeSource` 比对；
  - `--repair` 模式下仅在校验 `resolved_root in target.parents` 且非软链逃逸后执行 `shutil.rmtree`。
- `reconcile_stale_sources(session, *, kb_id=None, stale_minutes=60, repair=False) -> dict`：
  - 查找 `status in {"pending", "parsing", "chunked", "indexing", "deleting"}` 且 `updated_at < now - timedelta(minutes=stale_minutes)` 的来源，以及 `graph_status == "building"` 超阈值的来源；
  - `--repair` 模式下尝试非阻塞获取 `source_lock(session, source.id)`：若能获取到锁，说明确已无 Worker 持有该任务，安全将卡死来源标为 `status="failed"`, `failed_stage="reconcile"`（对 `graph_status == "building"` 标为 `graph_status="failed"`），若锁被占用（`SourceBusyError`）则跳过不误杀。
- CLI 入口：`python -m backend.scripts.reconcile_kb [--dry-run | --repair] [--kb-id ID] [--stale-minutes 60] [--json] [--strict]`。

### 6.3 LLM Prometheus 埋点（`backend/app/services/qa/llm_adapter.py`）
- 在 `LangChainLLMProvider.generate()` 与 `LangChainLLMProvider.stream()` 中记录耗时 `time.perf_counter()`：
  - 提取模型名 `model_name = getattr(self.model, "model_name", None) or getattr(self.model, "model", None) or type(self.model).__name__`；
  - 正常结束时 `LLM_CALLS_TOTAL.labels(model=model_name, status="ok").inc()`，异常时 `LLM_CALLS_TOTAL.labels(model=model_name, status="error").inc()`，并在 `finally` 中 `LLM_CALL_DURATION.labels(model=model_name).observe(duration)`。

### 6.4 前端构建拆包与依赖裁剪（`frontend/`）
- `frontend/src/utils/chatMarkdownRenderer.ts`：
  - 将全量 `import hljs from "highlight.js"` 替换为按需注册 `highlight.js/lib/core` + 高频技术语种（`bash`, `python`, `typescript`, `javascript`, `json`, `sql`, `yaml`, `xml`/`html`, `css`, `markdown`, `diff`, `go`, `java`, `rust`），避免将 190+ 冷门语言语法打包进生产 bundle；未知语言统一安全回退 HTML 转义纯文本，避免 `highlightAuto` 遍历全语种导致的构建体积和运行时开销。
- `frontend/package.json`：
  - 核实 `mermaid` 未在任何源码中被 `import`（`chatMarkdownRenderer.ts` 仅输出 `<pre class="mermaid">` HTML 结构，未调用 `mermaid.render`）。移除未使用的 `mermaid` 依赖或保持按需懒加载规范（若二期需要渲染 Mermaid，通过 `await import("mermaid")` 动态加载，不打入首屏）。
- `frontend/vite.config.ts`：
  - 配置 `build.rollupOptions.output.manualChunks` 将体积较大的第三方包拆分为独立静态 chunk（`vue-vendor`、`tdesign-vendor`、`markdown-vendor`），并设置合理的 `chunkSizeWarningLimit`。

### 6.5 全链路容器冒烟脚本（`backend/scripts/smoke_e2e.py`）
- 纯标准库 `urllib` + `json` 编写（不额外引入新第三方依赖），支持 CLI 参数：
  - `--base-url`（默认 `http://127.0.0.1:8000`）
  - `--username` / `--password`
  - `--timeout`（异步入库轮询超时，默认 `90` 秒）
  - `--skip-chat`（无外部 LLM Key 环境可验证除生成外的全链路或验证受控降级）
- 覆盖步骤：`GET /health/live` → `GET /health/ready` → `GET /metrics` → `POST /api/auth/token` → `GET /health/dependencies` → 创建测试 KB → 上传文本/Markdown（`async_process=true`）并轮询至 `ready` → 混合检索 `GET /search?mode=hybrid` → 图谱接口 `GET /graph` → 创建 RAG 会话并读取 SSE 事件流 → 删除来源与测试 KB（清理现场）。

---

## 7. 与其他模块的交互方式

1. **与 Phase 2 入库锁与资产目录**：
   - `reconcile_kb.py` 复用 `backend.app.services.kb_pipeline.source_lock` 与 `build_kb_vector_backend`，确保修复卡死来源时不会与正在运行的 Celery Worker 发生竞态冲突；
   - 复用 `Settings.kb_asset_dir` 作为资产根路径，与 `ingestion/pipeline.py`、`knowledge_bases.py` 目录层级（`{kb_id}/{source_id}/`）保持 100% 一致。
2. **与 Phase 3/4 检索、图谱与问答层**：
   - `LangChainLLMProvider` 埋点直接消费 `observability.py` 中预留的 `LLM_CALLS_TOTAL` / `LLM_CALL_DURATION`，由 `factory.py` 注册的 `/metrics` 统一暴露；
   - 系统级集成测试覆盖 `HybridGraphRetriever` + `KnowledgeQAService` + `/api/chat` 的完整闭环与大文档双轨预算上限验证。
3. **与二期扩展规范（`06-二期扩展接入规范.md`）**：
   - 通过测试锁定 `ChatSession.agent_mode == "react"` 当前返回 `error(UNSUPPORTED_MODE)` + `done(status="unsupported_mode")` 的受控契约，明确二期以 `ports.py` + `EvidenceBundle` + 原生 Tool Calling 接入的边界。

---

## 8. 异常处理与边界情况

| 异常场景 | 处理策略 |
| --- | --- |
| 对账时 Milvus 未配置或集合尚未创建 | `reconcile_vectors` 安全跳过并返回 `status="skipped"`（附明确原因），不阻断 MySQL 图谱、磁盘资产与卡死状态对账。 |
| 对账期间有正在上传/向量化的活跃文档 | 对处于 `pending/parsing/chunked/indexing` 且未超 `--stale-minutes` 的来源，保留其已写入向量与资产目录，绝不误判为孤立数据删除。 |
| `--repair` 处理卡死来源时发现 Worker 实际仍在运行 | 尝试非阻塞 `source_lock(session, source_id)`；若触发 `SourceBusyError` 则跳过该来源并在报告中标记 `skipped_busy`。 |
| 磁盘目录含软链接或异常路径 | 强制 `.resolve()` 后校验 `resolved_root in target.parents`，拒绝越权目录删除。 |
| Docker Compose 首次启动时 MySQL/Milvus 尚在初始化 | 为 `mysql`、`redis`、`milvus` 配置 `healthcheck`，`api`/`worker` 依赖健康状态；`alembic upgrade head` 幂等执行，如连接瞬断由容器 `restart: on-failure` 或启动重试脚本兜底。 |
| `highlight.js` 遇到未注册冷门代码块语言 | 捕获并安全转义 HTML 纯文本渲染，不抛异常、不中断 Markdown 流式展示。 |

---

## 9. 测试方案及验收标准

### 9.1 自动化测试清单（零外部网络依赖）
1. **`tests/test_reconcile_kb.py`（新增）**：
   - 构造孤立向量、过期代数向量、孤立 `KgEntityEvidence`/`KgRelationEvidence`、孤立 `KgRelation`/`KgEntity`、孤立磁盘目录（含路径逃逸防御）、以及超时卡死来源与活跃持锁来源；
   - 验证 `--dry-run` 准确报告全部异常且对 DB/向量/磁盘零修改；
   - 验证 `--repair` 精准清理孤立数据、保留活跃来源与共有实体、并将未持锁的卡死来源推进为 `failed(failed_stage="reconcile")`；修复后再次 `--dry-run` 异常数为 `0`。
2. **`tests/test_system_acceptance.py`（新增）**：
   - **多租户与 KB RBAC 全矩阵越权拦截**：跨租户用户、非成员用户、`viewer`/`editor`/`owner` 对 KB 详情/成员/上传/删除/检索/图谱/对话会话的完整权限校验；
   - **并发锁与大文档双轨预算上限**：模拟长文档（多章节、表格与代码块保护）按 `kb.chunk_config` 切分入库后，验证 `HybridGraphRetriever` 严格遵守 `budget_chars` 与 `75%–80% / 20%–25%` 双轨配额；
   - **可观测性与健康探针**：验证 `GET /health/live`、`GET /health/ready`、`GET /health/dependencies`（含认证校验）及 `/metrics` 输出 `http_requests_total`、`llm_calls_total`、`llm_call_duration_seconds`；
   - **二期扩展预留契约验证**：验证 `agent_mode == "react"` 会话返回 `UNSUPPORTED_MODE` 受控事件与持久化记录，以及 `EvidenceBundle` / `ports.py` Protocol 运行时一致性。
3. **覆盖率补齐（达标 `>= 80%`）**：
   - 运行 `pytest --cov --cov-report=term-missing` 识别未覆盖核心路径（如边界异常处理、CLI/服务分支），补充对应测试直至总体覆盖率稳定 `>= 80%`。

### 9.2 全栈质量与部署门禁
- `pytest --cov` 全量通过且覆盖率 `>= 80%`；
- `ruff check .` 零错误；
- `pyrefly check` 零错误；
- 前端 `cd frontend && npm run build`（`vue-tsc -b && vite build`）稳定通过且无超大主包警告；
- `docker compose config` 校验合法；在具备 Docker 引擎环境通过 `docker compose up -d --build` 与 `smoke_e2e.py` 全链路冒烟验证。

---

## 10. 后续扩展方向

详见《[06-二期扩展接入规范](./06-二期扩展接入规范.md)》：
1. **ReAct 原生 Tool Calling Agent**：基于 `LLMProvider` 扩展工具调用协议，替换 `chat.py` 中的 `agent_mode == "react"` 占位分支，复用 `HybridGraphRetriever` 与 `GraphStore` 作为标准化工具；
2. **Auto-Wiki 知识维基引擎**：在 `KnowledgeBase` 文档与 `KgEntity`/`KgRelation` 之上，异步生成结构化 Wiki 概念词条与内链视图（对接前端已预留的 `.wk-wiki-link` 样式与 `kb_default_wiki_enabled` 开关）；
3. **外部数据源 Connectors 与多渠道集成**：复用 `KnowledgeSource.source_type` / `connector_id` / `external_id` 字段与 `docparser` 无状态解析能力，接入增量外部数据源同步与 MCP / 消息渠道服务。
