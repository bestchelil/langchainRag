# 技术文档 RAG 系统（langchainRag）

> 面向技术文档的知识库问答系统。文档上传、切片入库（Milvus）、检索问答（RAG）主链路已全部打通，提供 JWT/RBAC 鉴权与 Web 前端（登录 / 文档管理 / 分块看板 / 智能问答）。

---

## 1. 项目现状

| 能力 | 状态 | 说明 |
| --- | --- | --- |
| 文档上传与管理 | ✅ 已实现 | 扩展名/大小校验、落盘、写入 MySQL，软删 + 墓碑清扫 + 对账 |
| 鉴权与权限 | ✅ 已实现 | JWT 登录 + RBAC（`admin` / `uploader` / `viewer`） |
| 文档切分 | ✅ 已实现 | 中文结构感知切片，写入 `chunk_count`，状态机 `pending → ready/failed` |
| 向量化与 Milvus | ✅ 已实现 | bge-m3 embedding + Milvus 入库 / 检索 |
| 检索问答（RAG）接口 | ✅ 已实现 | `POST /api/ask`（检索 + 生成 + 引用来源） |
| 可观测性 | ✅ 已实现 | health / metrics / 限流 / 审计 / request-id / 优雅停机 |
| Web 前端 | ✅ 已实现 | 登录 / 文档管理 / 分块看板 / 智能问答（Vue 3） |

> 结论：RAG 主链路（上传 → 切片 → 向量化入库 → 检索问答）已完整可用，详见 `docs/` 目录下的实施与验收指南。

---

## 2. 技术栈与选型

| 组件 | 版本 | 用途 |
| --- | --- | --- |
| Python | >= 3.11 | 运行环境 |
| FastAPI | >= 0.143 | Web 框架（含 `/docs` 自动接口文档） |
| Uvicorn | >= 0.54 | ASGI 服务器 |
| SQLAlchemy | == 2.1.1 | ORM（2.0 风格：`DeclarativeBase` + `Mapped`/`mapped_column`） |
| PyMySQL | >= 1.1 | MySQL 驱动 |
| Pydantic | >= 2.14 | 数据校验与序列化 |
| pydantic-settings | >= 2.16 | 配置加载（`.env`） |
| LangChain / langchain-core | >= 1.4 | 大模型接入抽象 |
| langchain-openai | >= 1.7 | 通过 OpenAI 兼容协议接入 DeepSeek |
| python-multipart | >= 0.0.20 | 表单/文件上传解析 |
| uv | — | 包管理与虚拟环境（`uv.lock` 锁定依赖） |

选型要点：

- **DeepSeek 接入方式**：不走独立 SDK，而是复用 `langchain-openai` 的 `init_chat_model`，把 `base_url` 指到 `https://api.deepseek.com`（OpenAI 兼容协议），统一走 LangChain 的 `BaseChatModel` 抽象。
- **数据层**：采用 SQLAlchemy 2.0 声明式 + 类型化映射（`Mapped[...]`），配合 `pyright` 做静态类型检查。

---

## 3. 目录结构

```
langchainRag/
├── main.py                       # 入口：create_app() + uvicorn 启动（0.0.0.0:8000，reload=True）
├── pyproject.toml                # 项目元数据、依赖、pyright 配置
├── uv.lock                       # uv 锁文件
├── .gitignore
├── backend/
│   ├── .env                      # 环境配置（含密钥，已 gitignore，不入库）
│   ├── .env.example              # 环境配置模板（占位 Key）
│   ├── app/
│   │   ├── config.py             # Settings（pydantic-settings）+ get_settings 缓存
│   │   ├── factory.py            # create_app() 应用工厂
│   │   ├── schema.py             # Pydantic 输出模型（APIModel/ORMModel 基类）
│   │   ├── api/
│   │   │   └── documents.py      # 文档上传/列表路由
│   │   └── services/
│   │       ├── documents_service.py  # 上传落盘 + 入库业务逻辑
│   │       └── model_factory.py      # DeepSeek 模型创建封装
│   ├── db/
│   │   ├── base.py               # DeclarativeBase 基类
│   │   ├── models.py             # PolicyDocument 等 ORM 模型
│   │   └── session.py            # get_engine / get_session_factory（懒加载）+ get_db 依赖
│   ├── data/
│   │   └── upload/               # 上传文件落盘目录（已 gitignore）
│   └── scripts/                  # 维护脚本
│       ├── init_db.py            # 建表
│       ├── db_check.py           # 数据库连接 + 建表体检
│       ├── check_model.py        # 冒烟测试 DeepSeek 调用
│       └── documents_check.py    # 文档模块诊断（路由/表/行/schema）
├── docs/
│   └── fix-guide.md              # 后端缺陷修复手册（功能类已按手册落地）
├── tests/
│   ├── test_config.py            # 配置加载验证（不读真实 .env，不需真实 Key）
│   ├── test_documents_api.py     # 接口自动化测试（SQLite 内存库）
│   ├── test_model_factory.py     # 模型工厂单测（不发起网络请求）
└── sample_data/
    └── fake.pdf                  # 上传接口的示例文档
```

---

## 4. 环境要求

> 当前开发与交付流程见 [部署与复验指南](docs/01-基础链路与运维/14-部署与复验指南.md)。下方历史示例中的业务名称不限定知识库领域，正式部署必须采用本节后的迁移及 worker 步骤。

- Python >= 3.11
- [uv](https://docs.astral.sh/uv/)（项目用 uv 管理依赖与虚拟环境）
- MySQL 8.0、Redis、支持 BM25 Function 的 Milvus standalone 2.5+（含其 etcd / MinIO 依赖）
- Node.js 22+ 与 npm（前端构建），可访问的 chat / embedding 模型服务
- Celery worker；仅启动 API 无法自动完成上传后的分块与索引

---

## 5. 快速开始

### 5.1 安装依赖

```powershell
uv sync --locked
```

会基于 `uv.lock` 在 `.venv` 中创建虚拟环境并安装依赖。

### 5.2 配置环境变量

复制 `backend/.env.example` 为 `backend/.env` 并按需修改：

```powershell
Copy-Item backend\.env.example backend\.env
```

```ini
# DeepSeek 模型
DEEPSEEK_API_KEY=sk-xxx
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_MODEL=deepseek-v4-flash
DEEPSEEK_TEMPERATURE=0.7

# 数据库（MySQL）
DATABASE_URL=mysql+pymysql://root:password@127.0.0.1:3306/gov_rag?charset=utf8mb4

# 上传
UPLOAD_PATH=data/upload
MAX_UPLOAD_SIZE=20
```

配置项说明见 §6。

### 5.3 初始化数据库

```powershell
uv run alembic upgrade head
```

使用 Alembic 创建并升级所有表。已有数据库先备份并检查 `uv run alembic current`；禁止对已有表直接 `stamp head` 跳过实际迁移。`db_check` 仅用于连接诊断，其 `create_all` 不能升级既有列结构。

### 5.4 启动服务

```powershell
uv run python main.py
```

服务监听 `http://127.0.0.1:8000`，接口文档在 `http://127.0.0.1:8000/docs`。另外两个终端分别运行：

```powershell
# Windows 使用 solo；Linux 可采用 prefork
uv run celery -A backend.app.core.celery_app:celery_app worker --pool=solo --loglevel=INFO

# 在 frontend 目录
npm ci
npm run dev -- --host 127.0.0.1
```

访问 Vite 输出的地址（通常为 `http://127.0.0.1:5173`），开发代理将 `/api` 转发至 8000。文档、分块和问答接口均需登录，首次部署先创建用户。生产环境必须构建前端并配置同源反向代理，API 不直接托管前端静态文件。

### 5.5 冒烟验证

```powershell
# 验证 DeepSeek 调用是否通（会消耗少量 API 额度）
uv run python -m backend.scripts.check_model

# 跑测试（不需要 MySQL、不需要真实 Key）
uv run pytest --cov=backend --cov-report=term-missing

# 手工上传示例文件
.\tests\manual_upload.ps1 -Topic "人才政策" -EffectiveDate 2026-01-01
```

---

## 6. 配置说明

`Settings`（`backend/app/config.py`）通过 `pydantic-settings` 从 `backend/.env` 读取，`extra="forbid"`（未知字段会启动报错，防止拼写错误被静默忽略），`get_settings()` 用 `lru_cache` 缓存单例。

| 配置项 | 类型 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `DEEPSEEK_API_KEY` | str | ✅ | — | DeepSeek API Key |
| `DEEPSEEK_BASE_URL` | str | ❌ | `https://api.deepseek.com` | 模型服务地址 |
| `DEEPSEEK_MODEL` | str | ❌ | `deepseek-v4-flash` | 使用的模型名 |
| `DEEPSEEK_TEMPERATURE` | float | ❌ | `0.7` | 模型温度（`create_model` 未显式传参时生效） |
| `DATABASE_URL` | str | ✅ | — | SQLAlchemy 连接串，须以 `mysql+` 开头 |
| `APP_NAME` | str | ❌ | `技术文档RAG系统` | 应用名（用于 OpenAPI 标题） |
| `DEBUG` | bool | ❌ | `True` | 调试开关 |
| `API_PREFIX` | str | ❌ | `/api` | 路由前缀 |
| `UPLOAD_PATH` | Path | ❌ | `backend/data/upload` | 上传文件落盘目录（相对路径自动锚定到 `backend/`） |
| `MAX_UPLOAD_SIZE` | int | ❌ | `20` | 上传大小上限（MB） |

---

## 7. 架构设计

采用典型的分层结构：**路由（api）→ 服务（services）→ 数据（db）**，并通过应用工厂组织。

```
HTTP 请求
   │
   ▼
api/documents.py        路由层：参数校验、异常转 HTTP 状态码、依赖注入 session
   │
   ▼
services/documents_service.py   业务层：扩展名/大小校验、落盘、建 ORM 对象、commit
services/model_factory.py       模型层：创建 DeepSeek 模型
   │
   ▼
db/models.py            数据模型（PolicyDocument）
db/session.py           引擎 / 会话工厂 / get_db 依赖
```

关键设计点：

1. **应用工厂**（`factory.py`）：`create_app()` 统一构造 FastAPI 实例、注册路由、定义根路由，`main.py` 只负责启动，避免「导入即起服务」。
2. **配置单例**（`config.py`）：`get_settings()` 用 `lru_cache` 缓存，全局只读一份配置。
3. **数据库会话**（`session.py`）：`get_engine` / `get_session_factory` 用 `lru_cache` 懒加载（导入不再连库），`get_db` 作为 FastAPI 依赖为每个请求创建独立 `Session`，请求结束自动关闭；引擎配置了 `pool_pre_ping=True`、`pool_recycle=3600`，MySQL 连接会 `SET time_zone='+00:00'` 使 `func.now()` 落在 UTC。
4. **ORM → Schema 映射**（`schema.py`）：`DocumentOut` 通过 `from_attributes=True` 直接从 ORM 对象序列化，路由 `response_model` 统一约束输出结构。
5. **异步与同步边界**：上传端点声明为普通 `def`，Starlette 自动把落盘 / `commit` / `refresh` 这些阻塞调用丢进线程池，避免阻塞事件循环。

---

## 8. 数据模型

表 `policy_document`（`backend/db/models.py`）：

| 字段 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `id` | String(36) | PK | UUID，`new_id()` 生成 |
| `filename` | String(255) | — | 原始文件名 |
| `stored_path` | String(500) | — | 落盘后的存储路径（绝对路径） |
| `content_type` | String(100) | — | 上传的 MIME 类型 |
| `topic` | String(100) | 索引 | 政策主题（如「人才政策」） |
| `effective_date` | Date | 索引 | 生效日期，可空 |
| `status` | Enum | 索引，默认 `pending` | `pending` / `ready` / `failed` |
| `error_message` | Text | — | 失败原因，可空 |
| `chunk_count` | Integer | 默认 0 | 切分后的分块数 |
| `index_version` | Integer | 默认 1 | 索引版本号 |
| `created_at` / `updated_at` | DateTime | `server_default=func.now()` | `TimestampMixin` 提供 |

状态枚举（`DocumentStatus`）：`pending` → `ready` / `failed`。目前**只有 `pending` 会被写入**，`ready`/`failed` 尚无产生路径（见 §11）。

---

## 9. 接口文档

服务启动后可直接访问 `/docs` 查看 Swagger UI。当前注册的路由：

### 9.1 健康/根路由

```
GET /
```

返回：

```json
{ "name": "技术文档RAG", "docs": "/docs", "message": "服务已启动" }
```

### 9.2 上传文档

```
POST /api/documents
Content-Type: multipart/form-data
```

| 表单字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `file` | file | ✅ | 支持 `txt` / `pdf` / `doc` / `docx` |
| `topic` | string | ❌ | 政策主题（≤100 字符） |
| `effective_date` | date | ❌ | 生效日期，格式 `YYYY-MM-DD` |

成功返回 `200`，body 为 `DocumentOut`：

```json
{
  "id": "5f2b...",
  "filename": "fake.pdf",
  "content_type": "application/pdf",
  "topic": "技术文档",
  "effective_date": "2026-01-01",
  "status": "pending",
  "error_message": null,
  "chunk_count": 0,
  "index_version": 1,
  "created_at": "2026-10-22T13:00:00"
}
```

错误语义：扩展名不支持 / 无扩展名 / `topic` 超长 → `400`；文件超大小上限 → `413`；`limit/offset` 越界 → `422`。

### 9.3 文档列表

```
GET /api/documents
```

查询参数：

| 参数 | 类型 | 默认 | 约束 |
| --- | --- | --- | --- |
| `limit` | int | `50` | `1 ≤ limit ≤ 200` |
| `offset` | int | `0` | `offset ≥ 0` |

返回 `list[DocumentOut]`，按 `created_at` 倒序、`id` 倒序（同秒数据也有确定顺序），支持分页。

### 9.4 检索问答（RAG）

```
POST /api/ask
Content-Type: application/json
Authorization: Bearer <token>
```

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `question` | string | ✅ | 用户问题（≤2000 字符） |
| `top_k` | int | ❌ | 召回分块数，默认 `5`，范围 `1–20` |

返回 `ApiResponse<AskResponse>`：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "answer": "根据《高校毕业生落户实施细则》……",
    "sources": [
      {
        "document_id": "5f2b...",
        "seq": 3,
        "content": "……",
        "score": 0.87,
        "filename": "落户政策.txt",
        "topic": "人才政策"
      }
    ]
  }
}
```

语义：从 Milvus 召回最相关的 `top_k` 个分块，组装提示词后交由 DeepSeek 生成回答，`sources` 为引用来源（`score` 为余弦相似度，越大越相关）。召回为空仍返回 `200`，模型会说明知识库无相关信息。

---

## 10. 测试

测试策略：**接口测试不依赖 MySQL、不消耗真实 API Key**——用内存 SQLite + `StaticPool` 建表，通过 monkey-patch 替换 `documents_service.get_settings`，再借助 FastAPI `TestClient` + `dependency_overrides` 覆盖 `get_db`。

```powershell
uv run pytest --cov=backend --cov-report=term-missing
```

测试覆盖上传校验、鉴权与角色、分页、落盘失败、模型与问答、来源元信息、检索及索引恢复；具体数量与通过情况以当前运行输出为准。质量门禁同时运行 `uv run ruff check .` 和 `uv run pyrefly check`，前端运行 `npm run build`。

> `tests/test_database.py` 已删除——「连真实 MySQL + create_all」属于环境体检，不是自动化测试，由 `backend/scripts/db_check.py` 替代。

---

## 11. 已知问题与待办

早期功能类与安全类缺陷（零认证、无审计、无删除、无去重、切片/向量化/问答未接入等）已在后续迭代落地，详见 `docs/` 目录实施指南。当前待改进：

| 问题 | 说明 |
| --- | --- |
| 检索并发 | `search_chunks` 的 embedding + Milvus 检索为同步阻塞，高并发下建议用 `run_in_threadpool` 隔离 |
| 上下文长度 | 问答提示词对召回上下文有截断，超长文档多路召回可进一步优化 |
| 生产部署 | 业务准确率、并发容量和备份恢复需结合目标环境专项验收 |

---

## 12. 开发规范

本项目目前的代码风格约定（从现有代码归纳）：

- **类型标注**：全面使用类型注解（含 `Mapped[...]`、`str | None` 等 3.10+ 语法），配 `pyright` 静态检查。
- **中文注释**：关键设计决策、非显而易见的逻辑用中文注释说明（如 `config.py`、`schema.py`、`tests/` 中的 monkey-patch 步骤）。
- **依赖注入**：数据库会话通过 FastAPI `Depends(get_db)` 注入，不在路由内自建会话。
- **配置集中**：所有环境相关配置集中在 `Settings`，业务代码通过 `get_settings()` 获取，不散落硬编码。
- **枚举优先**：状态用 `str, enum.Enum` 定义（`DocumentStatus`），避免魔法字符串。
- **测试隔离**：单测不碰真实外部依赖（MySQL / 真实 API），用内存库 + monkey-patch 隔离。
- **维护脚本**：诊断类逻辑放 `backend/scripts/`，与业务代码分离，用 `python -m` 方式运行。

---

## 13. 后续规划（Roadmap）

主链路（鉴权 → 切片 → 向量化入库 → 检索问答 → 前端）已全部打通，后续按优先级：

1. **数据运维**：使用现有 Alembic 迁移链升级结构，完善源文件与索引备份恢复演练。
2. **检索质量**：调优 embedding 与召回策略（多路召回、重排、上下文窗口）。
3. **性能与并发**：把同步的 embedding/检索改到线程池，引入缓存。
4. **前端体验**：问答流式输出、引用跳转、文档管理增强。
5. **生产化**：容器化部署、监控告警、密钥管理收敛。
