# langchainRag · 多知识库 RAG + Graph 知识平台

> 参考腾讯开源 [WeKnora](https://github.com/Tencent/WeKnora) 架构思想，基于 **Python / FastAPI / Vue 3** 独立设计实现的多知识库智能问答与知识管理平台。  
> 覆盖从 **多引擎文档解析 → 异步增量入库 → 多路混合检索与精排 → 流式 RAG / ReAct Agent → 双后端 GraphRAG（MySQL / Neo4j）→ Auto-Wiki 自动维基 → 外部连接器 / MCP / IM 渠道接入** 的完整链路。

---

## 一、核心能力一览

| 模块 | 核心实现 |
| --- | --- |
| **认证与权限隔离** | Argon2id 密码哈希、带 `exp` / `sub_type` 的 JWT、多租户隔离与知识库级 RBAC（`owner` / `editor` / `viewer`） |
| **独立文档解析（`docparser`）** | 独立 gRPC `docreader` 服务、多引擎注册路由（远程 gRPC / HTTP / 本地 PDF / Office）与本地兜底、文件类型嗅探、HTML 表格规范化 |
| **异步增量入库与进度追踪** | 父子分块（小块召回 / 大块展开）、低信息与目录噪声过滤、`generation` 原子切换、MySQL 独立连接互斥锁、统一 `kb_job` 任务进度条（支持取消与续传） |
| **混合检索与 RAG 问答** | Dense + BM25（`jieba`）+ 图谱子图多路召回 → SQL 权威回表校验 → RRF 融合 → Cross-Encoder / 词级 MMR 重排 → 双轨预算分配 → 分层澄清门控 → SSE 流式输出 |
| **ReAct 原生 Tool Calling Agent** | 多步循环推理、步数熔断、非法工具调用自修复、只读工具限权、Docker 无网只读 Python 沙箱、受控降级（`retrieval_only` / `failed`） |
| **GraphRAG 知识图谱** | 单阶段/两阶段实体关系抽取、分块级检查点断点续传、多账号 LLM 端点池与指数退避冷却、MySQL / Neo4j + APOC 双后端统一经 `get_graph_store()` 切换、交互式图谱画布 |
| **Auto-Wiki 自动知识维基** | 两阶段生成、逐页提交断点续传、单遍非重叠词边界 `[[双链]]` 替换、断链/坏链/截断 JSON/孤儿页 Lint 健康检查 |
| **外部数据源 Connectors** | Local Dir（白名单沙箱）、Web Crawl（SSRF + DNS 解析 IP 校验）、S3、Notion + Celery Beat Cron 定时同步 + AES-256-GCM（`enc:v2:`）认证加密（兼容 `enc:v1:`） |
| **MCP Server 与 IM Channels** | 独立只读 MCP JSON-RPC 2.0（Token 仅存 SHA-256 哈希）；飞书 / 钉钉 / 企业微信 Webhook 验签 + Redis 跨副本 `SET NX EX` 防重放（异常回退内存） |
| **运维与可观测性** | `/health/live` · `/health/ready` · `/health/dependencies`、Prometheus `/metrics`（路由模板防高基数 + LLM 耗时埋点）、三方数据一致性对账（`reconcile_kb`）、开发/生产分离 Docker Compose |

---

## 二、系统架构总览

### 2.1 分层组件架构

```mermaid
flowchart TB
    subgraph Client["接入层"]
        Web["Vue 3 + TypeScript + TDesign\n(Nginx 静态托管 / 反向代理)"]
        MCPClient["MCP 客户端\n(JSON-RPC 2.0 + Bearer Token)"]
        IM["飞书 / 钉钉 / 企业微信\nWebhook 回调"]
    end

    subgraph API["API 网关与编排层 (FastAPI · 64 路径 / 83 操作)"]
        MW["中间件栈\nMetrics -> RequestID -> AccessLog\nCORS / slowapi 限流 / 全局异常处理"]
        Routers["9 组业务路由 + 健康探针 / /metrics\nauth · knowledge_bases · jobs · connectors\ngraph · wiki · chat · mcp_server · channels"]
        Auth["认证与隔离\nArgon2id · JWT · 多租户 · KB RBAC"]
    end

    subgraph Core["核心领域服务 (Ports & Adapters)"]
        Ingestion["入库编排 (kb_pipeline / ingestion)\n来源锁 · generation 切换 · kb_job 进度"]
        Retrieval["检索与重排 (retrieval / reranker)\nDense + BM25 + Graph -> SQL 校验 -> RRF -> MMR"]
        QA["问答与 Agent (qa / agent)\n流式 RAG · 澄清门控 · ReAct · Docker 沙箱"]
        GraphWiki["知识衍生 (graph_rag / wiki)\n实体关系抽取 · 断点续传 · Auto-Wiki / Lint"]
        Conn["生态接入 (connectors / mcp / channels)\nAES-256-GCM · SSRF 防护 · Redis 防重放"]
        LLMPool["多账号模型池 (llm_pool)\n最少在途调度 · 指数退避冷却 · 故障切换"]
    end

    subgraph Workers["异步任务与解析服务"]
        DocReader["docreader gRPC 服务\n多引擎解析 / 流式出图 / 本地兜底"]
        Worker["Celery Worker\n入库 · 图谱抽取 · Wiki 生成 · 连接器同步"]
        Beat["Celery Beat\nCron 定时同步调度"]
    end

    subgraph Data["存储与外部依赖"]
        MySQL["MySQL 8.0\n业务元数据 · 切片 · 图谱 · Wiki · kb_job"]
        Milvus["Milvus 2.5+\n隔离集合 (Dense + BM25 稀疏向量)"]
        Redis["Redis 7\nCelery Broker/Result · IM 防重放"]
        Neo4j["Neo4j + APOC (可选)\n图谱双后端切换"]
        Ext["外部服务\nOpenAI 兼容 LLM / Embedding / Rerank\nS3 · Notion · 目标网页"]
    end

    Web --> MW
    MCPClient --> MW
    IM --> MW
    MW --> Auth --> Routers
    Routers --> Ingestion & Retrieval & QA & GraphWiki & Conn
    QA --> Retrieval
    GraphWiki --> LLMPool
    QA --> LLMPool

    Ingestion --> DocReader
    Ingestion -.->|异步入队| Redis
    GraphWiki -.->|异步入队| Redis
    Conn -.->|异步/定时入队| Redis
    Beat --> Redis
    Redis --> Worker
    Worker --> DocReader & Ingestion & GraphWiki & Conn

    Ingestion --> MySQL & Milvus
    Retrieval --> MySQL & Milvus
    GraphWiki --> MySQL
    GraphWiki -.->|NEO4J_ENABLE=true| Neo4j
    Conn --> Redis & Ext
    Ingestion --> Ext
    Retrieval --> Ext
    LLMPool --> Ext
```

### 2.2 核心数据流一：异步入库与知识构建链路

```mermaid
flowchart LR
    Upload["上传文件 / 连接器增量拉取"] --> Lock["来源级 MySQL 互斥锁\n写入 kb_job 任务记录"]
    Lock --> Parse["docreader gRPC 多引擎解析\n类型嗅探 · 图片落盘 · HTML 表格规范化"]
    Parse --> Split["父子两级结构保护切分\n低信息与目录噪声过滤"]
    Split --> ChunkDB["写入 MySQL (chunked 检查点)\n失败重试不丢已解析切片"]
    ChunkDB --> Embed["批量向量化 (OpenAI 兼容)\n按 KB / 模型 / generation 隔离写入 Milvus"]
    Embed --> Promote["CAS 切换 active_generation\n清理旧代数过期向量"]
    Promote --> Ready["来源置为 ready\n(RAG 主链路即时可用)"]
    Ready -.->|可选| Graph["GraphRAG 实体关系抽取\n分块级断点续传 -> MySQL / Neo4j"]
    Graph -.->|可选| Wiki["Auto-Wiki 两阶段生成\n逐页提交 -> [[双链]] -> Lint 体检"]
```

- **故障隔离**：图谱抽取与 Auto-Wiki 均与 RAG 主链路解耦，任一衍生阶段失败不会阻塞文档检索与问答。
- **幂等与续传**：解析与切片完成后先落盘检查点；图谱抽取按分块记录进度与配置指纹，Auto-Wiki 逐页提交事务，支持中断后跳过已完成单元继续执行。

### 2.3 核心数据流二：混合检索与流式问答 / Agent 链路

```mermaid
flowchart LR
    Q["用户提问 (RAG / ReAct)"] --> Scope["JWT 与多租户 / KB 权限范围校验"]
    Scope --> Dense["Dense 向量召回\n(Milvus HNSW)"]
    Scope --> Sparse["BM25 稀疏召回\n(jieba 分词 + Milvus)"]
    Scope -.->|启用图谱| Subgraph["图谱子图检索\n(MySQL / Neo4j)"]
    Dense & Sparse & Subgraph --> Verify["SQL 权威回表校验\n剔除幽灵 / 已删 / 越权切片"]
    Verify --> RRF["RRF 多路融合排序"]
    RRF --> Rerank["Cross-Encoder 外部重排\n或本地词级 MMR 多样性重排"]
    Rerank --> Budget["双轨上下文预算分配\n子块定位 -> 父块合并展开"]
    Budget --> Gate["分层澄清门控\n(answer / clarify)"]
    Gate -->|直接回答| Gen["LLM 流式生成 / ReAct 工具循环\n(可选无网只读 Python 沙箱)"]
    Gate -->|置信度不足| Clarify["返回澄清问题与候选选项"]
    Gen --> SSE["SSE 逐 Token 推送\n思考轨迹 + 溯源引用 + 持久化"]
```

### 2.4 关键工程设计

| 维度 | 设计要点 |
| --- | --- |
| **Ports & Adapters 解耦** | `backend/app/core/ports.py` 以 `Protocol` 抽象 `EmbeddingProvider`、`VectorStore` / `HybridVectorStore`、`RerankerProvider`、`LLMProvider`、`ToolCallingLLMProvider` 与 `GraphStore`，业务编排与底层 SDK 解耦，测试可零入侵替换实现。 |
| **四维数据隔离** | 所有向量与关系数据均按 **租户 / 知识库 / Embedding 模型 / `generation` 代数** 隔离；检索阶段强制回表 MySQL 校验来源与权限，杜绝脏读与越权召回。 |
| **并发与一致性** | MySQL 独立连接互斥锁避免跨 Worker 竞争与死锁；`reconcile_kb` 运维脚本支持 MySQL、本地资产目录、隔离 Milvus 三方一致性对账与安全清理。 |
| **单一事实源配置** | `backend/app/config.py` 基于 `pydantic-settings` 并开启 `extra="forbid"`，非法或拼写错误的配置项在启动时即快速失败。 |
| **默认闭合的安全边界** | 连接器与 IM 凭据采用 AES-256-GCM（`enc:v2:`）加密存储；Web Crawl 执行 SSRF 与 DNS 解析 IP 校验；Local Dir 限定白名单根目录；MCP Token 仅保存 SHA-256 哈希；ReAct Python 沙箱无网只读运行。 |
| **可观测性** | 全链路 `request_id` 结构化 JSON 日志、路由模板维度 Prometheus HTTP/LLM 指标（避免高基数）、三类健康探针与可选 OpenTelemetry 追踪。 |

---

## 三、目录结构

```text
langchainRag/
├── main.py                      # FastAPI 服务入口（create_app() + uvicorn）
├── pyproject.toml               # Python 依赖、ruff / pyrefly / pytest 配置
├── uv.lock                      # 锁定依赖版本
├── alembic.ini                  # Alembic 数据库迁移配置
├── docker-compose.yml           # 本地开发全栈编排（挂载源码便于热调试）
├── docker-compose.prod.yml      # 生产环境覆盖编排（不可变镜像 + 强密钥校验）
├── .env.example                 # 根目录 Docker Compose 环境变量模板
├── migrations/                  # 8 次 Alembic 表结构迁移（单头 e9f1b2c3d406）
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
│   │       ├── chunker.py          # 父子结构保护切分与低信息/目录噪声过滤
│   │       ├── kb_pipeline.py      # 异步入库、generation 切换与互斥锁
│   │       ├── knowledge_vector.py # 向量写入与 SQL 权威回表校验
│   │       ├── reranker.py         # 外部 Cross-Encoder + 本地词级 MMR 精排
│   │       ├── llm_pool.py         # 多账号端点池、最少在途调度与指数退避冷却
│   │       ├── jobs.py             # 统一异步任务进度跟踪与安全取消
│   │       ├── reconcile.py        # MySQL / Milvus / 本地资产三方对账
│   │       ├── retrieval/          # 多路混合检索、父块展开与双轨预算分配
│   │       ├── qa/                 # 流式 RAG 编排、LLM 适配器、分层澄清门控
│   │       ├── agent/              # ReAct Agent 执行器、只读工具与 Docker 沙箱
│   │       ├── graph_rag/          # 图谱抽取、检查点续跑、MySQL/Neo4j 双后端工厂
│   │       ├── wiki/               # Auto-Wiki 生成、双链替换与 Lint 体检
│   │       ├── connectors/         # 本地目录/网页/S3/Notion 同步、加密与 SSRF 防护
│   │       ├── mcp/                # MCP Server 只读工具与 Token 哈希鉴权
│   │       └── channels/           # 飞书/钉钉/企业微信验签与 Redis 防重放
│   ├── docparser/               # 独立文档解析组件与 gRPC 服务端
│   ├── proto/docreader/         # docreader gRPC proto 定义与生成代码
│   ├── db/                      # SQLAlchemy 2.0 ORM 模型定义
│   └── scripts/                 # 建用户、体检、对账与端到端冒烟脚本
├── frontend/                    # Vue 3 + TypeScript + TDesign 前端与 Nginx Dockerfile
├── eval/                        # RAG 检索质量量化评测脚本与样例黄金集
└── tests/                       # 35 个自动化测试文件（内存 SQLite + Fake/Mock 隔离）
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

**生产环境**（移除源码挂载，强制要求注入强密码，关闭数据库 / Redis / Milvus / gRPC 对外端口）：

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

所有自动化测试均采用内存 SQLite + Fake/Mock 隔离，不依赖真实 MySQL、Milvus 或付费 API Key（与 `.github/workflows/ci.yml` 一致）：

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

在内置离线样例集上的实测结果（`top_k=3`，仅验证多路融合编排逻辑，不代表真实线上模型得分）：

| 策略 | HitRate@3 | Recall@3 | MRR | NDCG@3 |
| --- | --- | --- | --- | --- |
| `dense_only` | 0.7000 | 0.7000 | 0.7000 | 0.7000 |
| `sparse_only` | 0.7000 | 0.7000 | 0.6500 | 0.6631 |
| `hybrid_rrf` | 1.0000 | 1.0000 | 0.9500 | 0.9631 |
| `hybrid_rrf_mmr` | 1.0000 | 1.0000 | 0.9500 | 0.9631 |

---

## 七、参考与致谢

- 系统整体分层与知识图谱 / Auto-Wiki / `docreader` 思路参考腾讯开源项目 [WeKnora](https://github.com/Tencent/WeKnora)，后端与前端均为 Python / FastAPI / Vue 3 独立实现。
