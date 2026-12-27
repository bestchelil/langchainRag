# langchainRag · 多知识库 RAG + Graph 知识平台

> 参考腾讯开源 [WeKnora](https://github.com/Tencent/WeKnora) 架构思想，基于 **Python / FastAPI / Vue 3** 独立设计实现的多知识库智能问答与知识管理平台。  
> 核心链路覆盖：**独立多引擎文档解析 → 异步增量入库与任务进度追踪 → 多路混合检索 + 精排 + 澄清门控 → 流式 RAG / ReAct Agent → 双后端 GraphRAG（MySQL / Neo4j）→ Auto-Wiki 自动维基 → 外部连接器 / MCP / IM 渠道接入**。

---

## 一、核心能力一览

| 模块 | 状态 | 核心实现亮点 |
| --- | --- | --- |
| **认证与权限隔离** | ✅ 已完成 | Argon2id 密码哈希、带 `exp` 与 `sub_type` 的 JWT、多租户隔离 + 知识库级 RBAC（`owner` / `editor` / `viewer`） |
| **独立文档解析（`docparser`）** | ✅ 已完成 | 独立 gRPC `docreader` 服务 + 多引擎路由与本地兜底 + 文件安全嗅探 + HTML 表格规范化 |
| **异步增量入库与进度追踪** | ✅ 已完成 | 父子分块（小段召回 / 大段展开）、低信息/目录噪声过滤、generation 原子切换、MySQL 独立连接互斥锁、统一 `kb_job` 进度条（支持安全取消与断点续传） |
| **混合检索与 RAG 问答** | ✅ 已完成 | Dense + BM25（`jieba`）双路召回 → **SQL 权威回表校验（防幽灵/越权切片）** → RRF 融合 → Cross-Encoder / 词级 MMR 重排 → 双轨预算分配 → 分层澄清门控 → SSE 真流式输出 |
| **ReAct 原生 Tool Calling Agent** | ✅ 已完成 | 多步循环推理、步数熔断、非法工具调用自修复、只读工具限权、Docker 无网只读 Python 沙箱、受控降级（`retrieval_only` / `failed`） |
| **GraphRAG 知识图谱** | ✅ 已完成 | 单阶段/两阶段实体关系抽取、分块级检查点断点续传、多账号 LLM 端点池与指数退避冷却、**MySQL / Neo4j + APOC 双后端统一经 `get_graph_store()` 切换**、交互式图谱画布 |
| **Auto-Wiki 自动知识维基** | ✅ 已完成 | 两阶段生成、逐页提交断点续传、单遍非重叠词边界 `[[双链]]` 替换、断链/坏链/截断 JSON/孤儿页 Lint 健康检查 |
| **外部数据源 Connectors** | ✅ 已完成 | Local Dir（沙箱白名单）、Web Crawl（SSRF + DNS 解析 IP 校验）、S3、Notion + Celery Beat Cron 定时同步 + **AES-256-GCM (`enc:v2:`)** 认证加密与脱敏（兼容旧版 `enc:v1:`） |
| **MCP Server 与 IM Channels** | ✅ 已完成 | 独立只读 MCP JSON-RPC 2.0（Token 仅存 SHA-256 哈希）；飞书/钉钉/企业微信 Webhook 验签 + **Redis 跨副本 `SET NX EX` 防重放**（异常回退内存） |
| **运维与可观测性** | ✅ 已完成 | `/health/live` · `/health/ready` · `/health/dependencies`、Prometheus `/metrics`（路由模板防高基数 + LLM 调用耗时埋点）、三方数据一致性对账（`reconcile_kb`）、Docker 开发/生产分离编排 |

> 初学者想用大白话快速看懂项目？直接读 [docs/03-学习指南/01-零基础看懂这个项目（大白话总览）.md](./docs/03-学习指南/01-零基础看懂这个项目（大白话总览）.md) 和 [02-动手学与面试通关路线.md](./docs/03-学习指南/02-动手学与面试通关路线.md)。

---

## 二、系统架构总览

```mermaid
flowchart LR
    UI["Vue 3 前端 (TDesign + Vite)"] --> API["FastAPI 应用 (64 路径 / 83 操作 / JWT + RBAC)"]
    API --> MySQL["MySQL 8.0 (业务/图谱/Wiki/任务账本)"]
    API --> Milvus["Milvus 2.5+ (Dense + BM25 混合检索)"]
    API --> Redis["Redis 7 (Celery 队列 + 防重放)"]
    API --> DocReader["docreader gRPC (独立文档解析)"]
    Redis --> Worker["Celery Worker (入库/图谱/Wiki/同步)"]
    Redis --> Beat["Celery Beat (Cron 定时调度)"]
    Worker --> MySQL
    Worker --> Milvus
    Worker --> DocReader
    API -.-> Neo4j["Neo4j + APOC (可选图谱后端)"]
    Worker -.-> Neo4j
```

核心工程设计原则：
- **Ports & Adapters 解耦**：`backend/app/core/ports.py` 以 `Protocol` 抽象 Embedding、VectorStore、Reranker、LLMProvider、ToolCallingLLMProvider 与 GraphStore，测试与替换实现零入侵。
- **单一事实源配置**：`backend/app/config.py` 基于 `pydantic-settings` 并开启 `extra="forbid"`，拼写错误启动即暴露。
- **安全边界默认闭合**：所有外部回调、爬虫、本地路径、代码沙箱、MCP Token 与数据库密文均具备独立防线。

---

## 三、目录结构

```text
langchainRag/
├── main.py                      # FastAPI 服务入口（create_app() + uvicorn）
├── pyproject.toml               # Python 依赖、ruff / pyrefly / pytest 配置
├── uv.lock                      # 锁定依赖版本
├── alembic.ini                  # Alembic 迁移配置（注释保留 ASCII，兼容 Windows GBK locale）
├── docker-compose.yml           # 本地开发全栈编排（挂载源码便于热调试）
├── docker-compose.prod.yml      # 生产环境覆盖编排（不可变镜像 + 强密钥校验）
├── .env.example                 # 根目录 Docker Compose 环境变量模板
├── migrations/                  # 8 次 Alembic 数据库表结构迁移（单头 e9f1b2c3d406）
├── backend/
│   ├── .env.example             # 后端业务环境变量完整模板
│   ├── Dockerfile               # 后端镜像构建（api / worker / beat / docreader 共用）
│   ├── app/
│   │   ├── config.py            # 全局配置单例 Settings
│   │   ├── factory.py           # FastAPI 应用工厂（路由/中间件/限流/异常）
│   │   ├── security.py          # Argon2id / JWT / 多租户 & 知识库级 RBAC
│   │   ├── api/                 # 9 组业务路由模块 + 健康检查 / 指标接口
│   │   ├── core/                # ports、celery_app、health、observability、retry、shutdown、telemetry
│   │   └── services/
│   │       ├── chunker.py       # 父子分块与低信息/目录噪声过滤
│   │       ├── kb_pipeline.py   # 异步入库、generation 切换与互斥锁
│   │       ├── knowledge_vector.py # 向量写入与 SQL 权威回表校验
│   │       ├── reranker.py      # 外部 Cross-Encoder + 本地词级 MMR 精排
│   │       ├── llm_pool.py      # 多账号端点池、最少在途调度与指数退避冷却
│   │       ├── jobs.py          # 统一异步任务进度跟踪与安全取消
│   │       ├── reconcile.py     # MySQL / Milvus / 本地资产三方对账
│   │       ├── retrieval/       # 多路混合检索、父块展开与双轨预算分配
│   │       ├── qa/              # 流式 RAG 编排、LLM 适配器（含指标埋点）、分层澄清门控
│   │       ├── agent/           # ReAct Agent 执行器、只读工具与 Docker 沙箱
│   │       ├── graph_rag/       # 图谱抽取、检查点续跑、MySQL/Neo4j 双后端与统一工厂
│   │       ├── wiki/            # Auto-Wiki 生成、双链替换与 Lint 体检
│   │       ├── connectors/      # 本地目录/网页/S3/Notion 同步、AES-256-GCM 加密与 SSRF 防护
│   │       ├── mcp/             # MCP Server 只读工具与 Token 哈希鉴权
│   │       └── channels/        # 飞书/钉钉/企业微信验签与 Redis 防重放
│   ├── docparser/               # 独立文档解析组件与 gRPC 服务端
│   ├── proto/docreader/         # docreader gRPC proto 定义与生成代码
│   ├── db/                      # SQLAlchemy 2.0 ORM 模型定义
│   └── scripts/                 # 建用户、体检、对账与端到端冒烟脚本
├── frontend/                    # Vue 3 + TypeScript + TDesign 前端与 Nginx Dockerfile
├── eval/                        # RAG 检索质量量化评测脚本与样例黄金集
├── tests/                       # 35 个自动化测试文件（内存 SQLite + Fake/Mock 隔离）
└── docs/
    ├── 01-架构设计/             # 总体架构、数据模型与路线图
    ├── 02-模块开发设计/         # Phase 0-5 及二期 Ext-1~Ext-7 详细设计
    └── 03-学习指南/             # 零基础大白话总览与 7 天读懂/面试通关路线
```

---

## 四、快速启动

### 方式 A：Docker Compose 一键全栈启动（推荐）

**开发环境**：

```powershell
Copy-Item backend\.env.example backend\.env   # 填入模型与向量服务 Key
docker compose up -d --build
```

- 前端入口：`http://127.0.0.1`
- 后端 API / Swagger：`http://127.0.0.1:8000/docs`
- 可选启用 Neo4j：`docker compose --profile neo4j up -d`（同时设 `NEO4J_ENABLE=true`）

**生产环境**（移除源码挂载，强制要求注入强密码，关闭数据库/Redis/Milvus/gRPC 公网端口）：

```powershell
Copy-Item .env.example .env                   # 修改强密码
Copy-Item backend\.env.example backend\.env   # 填入生产密钥与模型配置
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build
```

### 方式 B：本地源码开发

环境要求：Python >= 3.11、`uv`、Node.js 22+、MySQL 8.0、Redis 7、Milvus standalone 2.5+。

```powershell
# 1. 安装依赖并初始化数据库
uv sync --locked
Copy-Item backend\.env.example backend\.env
uv run alembic upgrade head
uv run python -m backend.scripts.create_user

# 2. 启动 API、Celery Worker、Celery Beat（三个终端）
uv run python main.py
uv run celery -A backend.app.core.celery_app:celery_app worker --pool=solo --loglevel=INFO
uv run celery -A backend.app.core.celery_app:celery_app beat --loglevel=INFO

# 3. 启动前端
Set-Location frontend
npm ci
npm run dev -- --host 127.0.0.1
```

---

## 五、质量门禁与测试

所有自动化测试均采用内存 SQLite + Fake/Mock 隔离，不依赖真实 MySQL、Milvus 或付费 API Key：

```powershell
# 后端代码规范、静态类型与测试覆盖率
uv run ruff check .
uv run pyrefly check
uv run pytest --cov --cov-report=term-missing

# 前端回归测试与类型/构建检查
Set-Location frontend
node --test acceptance.test.mjs
npm run build
```

---

## 六、RAG 检索量化评测（`eval/`）

提供可复现的 **HitRate@K、Recall@K、MRR、NDCG@K** 评测脚本，详见 [eval/README.md](./eval/README.md)：

```powershell
# 离线确定性回归（概念余弦模拟语义 + 项目真实 tokenize_zh/BM25/RRF/MMR）
uv run python -m eval.run_eval --top-k 3

# 线上真实知识库评测
uv run python -m eval.run_eval --live --kb-id <KB_ID> --dataset eval/my_golden.json --top-k 5
```

在内置离线样例集（包含零字面重叠改写与精确十六进制/宏名查询）上的实测结果（`top_k=3`，仅验证多路融合编排逻辑，不代表真实线上模型得分）：

| 策略 | HitRate@3 | Recall@3 | MRR | NDCG@3 |
| --- | --- | --- | --- | --- |
| `dense_only` | 0.7000 | 0.7000 | 0.7000 | 0.7000 |
| `sparse_only` | 0.7000 | 0.7000 | 0.6500 | 0.6631 |
| `hybrid_rrf` | 1.0000 | 1.0000 | 0.9500 | 0.9631 |
| `hybrid_rrf_mmr` | 1.0000 | 1.0000 | 0.9500 | 0.9631 |

---

## 七、Git 上传安全须知（不要提交到云端）

仓库 `.gitignore` 已默认排除以下内容，推送前请务必确认未通过 `git add -f` 误提交：

| 类别 | 典型路径 / 文件 | 原因 |
| --- | --- | --- |
| **密钥与环境配置** | `.env`、`backend/.env`、`.env.*`、`*.env`、`*.pem`、`*.key`、`*.p12`、`*.pfx` | 含 API Key、数据库密码、JWT 密钥与加密主密钥（仅提交 `.env.example` 与 `backend/.env.example` 模板） |
| **业务数据与本地库** | `backend/data/upload/`、`backend/data/kb_assets/`、`backend/data/_graph_checkpoints/`、`backend/data/input/`、`milvus.db*`、`*.db`、`*.sqlite*` | 用户上传原文、切图资产、断点文件与本地向量/关系数据库，体积大且含敏感业务数据 |
| **运行时缓存与日志** | `jieba.cache`、`celerybeat-schedule*`、`*.log`、`__pycache__/`、`*.py[cod]`、`.coverage`、`htmlcov/`、`eval/report*.json` | 可自动重新生成或属于本地运行痕迹 |
| **依赖、构建与临时产物** | `.venv/`、`node_modules/`、`frontend/dist/`、`frontend/.vite-tmp/`、`dist/`、`build/`、`.npm-cache/`、`.pnpm-store/`、`.ruff_cache/`、`.pytest_cache/`、`.mypy_cache/`、`.pyright/`、`pytest-of-*/`、`tests/.tmp/` | 体积庞大且依赖平台环境，应通过 `uv.lock` 与 `frontend/package-lock.json` 还原 |
| **编辑器与恢复记录** | `.idea/`、`.acl-recovery/`、`pdf_analysis/acceptance/reset_backups/` | 个人 IDE 配置与本地恢复元数据 |

> 推送前建议执行一次自检：`git status --short` 确认无 `.env` / 数据目录 / 缓存文件；并注意 `alembic.ini` 需保持纯 ASCII（Alembic 在中文 Windows 上默认按 `gbk` 读取该文件）。

---

## 八、参考与致谢

- 系统整体分层与知识图谱/Auto-Wiki/docreader 思路参考腾讯开源项目 [WeKnora](https://github.com/Tencent/WeKnora)，后端与前端均为 Python / FastAPI / Vue 3 独立实现。
- 详细架构演进与踩坑复盘见 [docs/README.md](./docs/README.md)。
