# 二期 Extension-2 模块开发设计文档：Auto-Wiki 知识维基引擎

> **状态**：✅ 已完成并验证（Extension-2 前后端实现与离线门禁已全部通过）  
> **所属阶段**：二期 Extension-2（基于 Phase 0–5 与 Extension-1 基线）  
> **遵循规范**：`docs/02-模块开发设计/06-二期扩展接入规范.md`（第二章红线约束 & 第四章 Auto-Wiki 知识维基引擎）  
> **涉及核心路径**：`backend/db/wiki_models.py`、`migrations/`、`backend/app/services/wiki/`（`store.py`、`evidence.py`、`generator.py`、`linkify.py`、`lint.py`、`tasks.py`）、`backend/app/services/kb_pipeline.py`、`backend/app/services/ingestion/pipeline.py`、`backend/app/api/wiki.py`、`backend/app/factory.py`、`backend/app/services/agent/tools.py`、`frontend/src/api/wiki/index.ts`、`frontend/src/utils/chatMarkdownRenderer.ts`、`frontend/src/views/knowledge/KnowledgeBase.vue`、`frontend/src/views/knowledge/wiki/`、`tests/`

---

## 1. 模块目标与职责

### 1.1 模块目标
在已完成的多知识库文档解析（`docparser`）、父子切分入库与 GraphRAG（`KgEntity` / `KgRelation` / `KgEntityEvidence`）底座之上，落地 **二期 Extension-2：Auto-Wiki 自维护知识维基引擎**。使知识库能够基于已就绪的文档切片与知识图谱异步编排生成结构化概念/实体/综述 Wiki 页面，支持三层目录组织、`[[slug]]` 双向内链、人工编辑与版本回滚、文档变更/删除时的**索引级精准标脏（`stale`）与局部增量刷新**，并通过只读工具与前端安全渲染融入问答闭环。

### 1.2 核心职责
1. **建立规范化、证据可索引的 Wiki 数据底座（`backend/db/wiki_models.py` + Alembic 迁移）**：
   - 新增 `wiki_folder`、`wiki_page`、`wiki_page_revision`、`wiki_page_evidence` 四张表，全部强制携带 `knowledge_base_id` 外键与复合索引；
   - 通过 `wiki_page_evidence` 将 Wiki 页面与 `KnowledgeSource`、`KnowledgeChunk`、`KgEntity` 多对多强绑定，彻底解决历史实现仅靠 JSON 数组全表扫描检索与无法精准标脏的问题。
2. **实现与 Phase 4 GraphRAG 协同的异步生成与增量维护引擎（`backend/app/services/wiki/`）**：
   - 基于已就绪的 `KnowledgeChunk` 与 `KgEntity` / `KgRelation` 聚合构建（不重造切片与实体抽取流水线）；
   - 通过独立异步 Celery 任务执行全库生成或 `stale` 页面增量局部刷新，受 `kb.retrieval_config.get("wiki_enabled", settings.kb_default_wiki_enabled)` 控制，**严禁阻塞文档入库 `ready` 主链路**；
   - 在 `delete_kb_source` 与 `stage_kb_source(force_reparse=True)` 时，按 `(knowledge_base_id, source_id)` 索引精确标脏受影响 Wiki 页面为 `status = "stale"`，同时尊重 `human_edited` 页面人工保护与 `version` 乐观锁。
3. **提供统一 RBAC 接口、图谱联动、断链自检（Lint）与 Agent 工具接入**：
   - 在 `backend/app/api/wiki.py` 统一挂载 `/api/knowledge-bases/{knowledge_base_id}/wiki/*`，全部接口严格经过 `require_kb_role(...)` 校验；
   - 支持页面 CRUD、版本历史 / Diff / 回滚、发布（`draft`/`stale` -> `published`）、目录树管理（限深 3 层）、`[[slug]]` 内链修复与健康检查（`lint`）、Wiki 关联图谱视图；
   - 可选为 Extension-1 ReAct Agent 挂载只读工具 `kb_wiki_lookup`（同样绑定 `authorized_kb_ids`）。
4. **前端安全渲染与维基浏览闭环（`frontend/`）**：
   - 升级 `frontend/src/utils/chatMarkdownRenderer.ts` 支持 `[[slug]]` 内链语法解析，经 `DOMPurify` 白名单严格清洗并阻断危险脚本协议；
   - 对接 `frontend/src/types/api.ts` 已预留的 `WikiPageSummary` / `WikiPageDetail` / `WikiFolderItem` / `WikiRevisionItem` / `WikiLintHealth` / `WikiGraphResponse` 契约，在 `KnowledgeBase.vue` 启用 Wiki 标签页与浏览/编辑/修订抽屉。

---

## 2. 功能需求及边界

### 2.1 本阶段包含（In Scope）
- **数据库模型与 Alembic 迁移**：
  - `wiki_folder`（树形导航目录，最多 3 级深度）；
  - `wiki_page`（支持 `entity` / `concept` / `summary` / `index` / `synthesis` / `comparison` 类型，状态枚举 `draft` / `published` / `stale`，含 `version` 乐观锁、`human_edited`、`last_edit_source`）；
  - `wiki_page_revision`（不可变历史快照，支持任意版本 `diff` 与 `rollback`）；
  - `wiki_page_evidence`（关联 `knowledge_base_id`、`page_id`、`source_id`、`chunk_id`、`entity_id` 及联合索引）。
- **核心维基编排服务（`backend/app/services/wiki/`）**：
  - `evidence.py`：从 `KnowledgeSource(status=="ready")`、`KnowledgeChunk` 与 `KgEntity`/`KgRelation`/`KgEntityEvidence` 提取候选主题与溯源证据，写入 `wiki_page_evidence`，并在文档删除/重解析时执行 O(单文档) 精确标脏；
  - `generator.py`：两阶段 Wiki 生成器（Phase A：按 `source_id` + 图谱实体生成或更新综述/概念草稿；Phase B：自动归档至目录并提取/维护双向内链与首页 `index`），含 LLM 异常降级与内容缩水防呆（Shrink Guard）；
  - `store.py`：页面增删改查、乐观锁校验（`409 Conflict`）、版本修订、Diff、回滚、发布及 3 级目录约束；
  - `linkify.py` & `lint.py`：`[[slug]]` 与别名内链自动链接、断链检测、孤儿页面检测与 `stale_evidence` 诊断；
  - `tasks.py`：独立 Celery 异步任务 `sync_kb_wiki_task`（全库生成 / 增量刷新 `stale` 页面）与同步测试可调用封装。
- **接口、Agent 与前端集成**：
  - `backend/app/api/wiki.py` 注册到 `backend/app/factory.py`；
  - `kb_pipeline.py` 与 `ingestion/pipeline.py` 接入标脏钩子与可选异步投递钩子（不阻塞 `ready`）；
  - `backend/app/services/agent/tools.py`：当授权 KB 开启 Wiki 且存在页面时，可选注册只读工具 `kb_wiki_lookup`；
  - `frontend/src/api/wiki/index.ts`、`frontend/src/utils/chatMarkdownRenderer.ts`（安全 `[[slug]]` 渲染）、`frontend/src/views/knowledge/KnowledgeBase.vue` 及 `wiki/` 子组件（注意同步更新 `frontend/vite.config.ts` 按需组件白名单以防构建缺组件）。

### 2.2 本阶段边界（Out of Scope）
- **不恢复旧版双路由冗余**：废弃历史 `e83bbe3^` 中割裂的 `/wiki-pages/*` 与 `/wiki/*` 双套路由，统一收敛到 `/api/knowledge-bases/{kb_id}/wiki/*` 一套规范化接口与权限模型。
- **不直接把 Wiki 替代 RAG 原文向量检索**：Wiki 作为知识编排与概念总览缓存层，问答底座仍以 `KnowledgeChunk` 与 `HybridGraphRetriever` 为权威事实来源。
- **不做外部 Wiki 双向同步（如写回 Notion/Confluence）**：外部数据源接入留待 Extension-3（Connectors）。

---

## 3. 整体实现思路

1. **为什么 Auto-Wiki 要直接构建在 Phase 2 切片与 Phase 4 GraphRAG 之上，而不是另起炉灶？**
   - 传统文档生成 Wiki 需要让 LLM 对所有文本重新提取“有哪些核心概念、哪些文档在讲同一个概念”，既消耗双倍 Token，又容易产生同义词分裂。
   - 本平台 Phase 4 已经通过两阶段图谱抽取沉淀了去重实体 `KgEntity`、跨文档关系 `KgRelation` 以及精确的 `KgEntityEvidence(entity_id, chunk_id, source_id)`。Auto-Wiki 直接以高频/高连接度 `KgEntity` 作为主题种子、以 `KgEntityEvidence` 回捞的 `KnowledgeChunk` 作为事实上下文，天然与知识图谱对齐、显著节省抽取成本，且每段 Wiki 叙述都有可验证的 `chunk_id` 与 `entity_id` 支撑。

2. **为什么必须引入独立 `wiki_page_evidence` 关联表，而不是复用旧版 JSON 字段？**
   - 历史 `e83bbe3^` 的 `WikiPage` 将 `source_refs`、`chunk_refs`、`evidence_refs` 存在 JSON 列中。当用户删除某个文档（`delete_kb_source`）或重新解析文档（`stage_kb_source(force_reparse=True)`）时，SQL 无法直接按 `source_id` 索引定位受影响的 Wiki 页面，只能拉取全库页面在 Python 中遍历 JSON（对应架构评审中的 P7 缺陷）。
   - 引入 `wiki_page_evidence` 并建立 `(knowledge_base_id, source_id)` 与 `(page_id)` 索引后，单文档撤回/重解析只需一条 `SELECT page_id ... WHERE kb_id=... AND source_id=...` 即可精准找出受影响页面并批量标为 `status = "stale"`，随后剥离失效证据行，复杂度降至 O(单文档关联页数)。

3. **为什么文档入库置 `ready` 与 Wiki 生成必须异步解耦，且人工编辑页不可被静默覆盖？**
   - Wiki 页面生成涉及综述汇总、概念词条撰写与内链梳理，单库首次生成耗时较长且依赖外部 LLM 稳定性。如果挂在 `run_kb_source_pipeline` 同步链路内，任何模型限流都会拖慢或卡死文档 `ready`，违反 `06` 规范第二章红线 3。
   - 因此规定：文档在向量索引完成后即置 `status = "ready"`，仅当 KB 开启 `wiki_enabled` 时**异步投递** `sync_kb_wiki_task`（投递失败仅打警告日志，不回滚文档 `ready`）。
   - 同时，借鉴并强化历史版本的人机协同保护：一旦用户在前端人工编辑过某个页面（`human_edited = True`），后台自动任务检测到源文档变更时，**仅标记为 `stale` 并记录版本修订建议，绝不直接覆写人类编辑的正文**，由人工决定合并刷新或重新发布。

4. **为什么 `[[slug]]` 内链渲染必须经由静态转义 + `DOMPurify` 严格白名单？**
   - 如果采用粗糙的正则直接替换原文 `[[slug]]` 为 `<a href="...">`，文档或模型输出中的恶意构造如 `[[javascript:alert(1)|点击]]` 或 HTML 属性注入可能绕过 Markdown 链接检查造成 XSS。
   - 正确做法：在 `chatMarkdownRenderer.ts` 中通过 Marked 自定义 inline tokenizer 或对 `[[slug]]` 仅匹配受控安全字符集（或对文本做严格 `encodeURIComponent` / HTML 属性转义），统一渲染为无危险协议的 `<a href="#wiki-${safeSlug}" class="wk-wiki-link" data-wiki-slug="${safeSlug}">`，并经过 `DOMPurify.sanitize`（不放行 `javascript:`/`vbscript:`/`data:`，仅保留白名单标签与 `data-wiki-slug` 属性），前端组件通过点击事件监听 `data-wiki-slug` 实现页内无刷新跳转。

---

## 4. 核心执行流程

### 4.1 文档入库触发与变更标脏（`stale`）联动流程

```mermaid
flowchart TD
    subgraph Ingest["文档入库 / 重解析 / 删除主链路"]
        A1["upload / retry -> run_kb_source_pipeline\n完成解析切分 -> 向量索引 -> 图谱抽取"] --> A2["KnowledgeSource.status = ready\n(主链路不受 Wiki 阻塞)"]
        A2 --> A3{"KB 开启 wiki_enabled?"}
        A3 -- "否" --> AEnd["结束"]
        A3 -- "是" --> A4["投递异步 Celery 任务\nsync_kb_wiki_task.delay(kb_id, source_id)"]

        D1["delete_kb_source 或\nstage_kb_source(force_reparse=True)"] --> D2["按 (kb_id, source_id) 索引查询\nwiki_page_evidence 受影响 page_id"]
        D2 --> D3["将受影响 WikiPage 标为 status = stale\n并清理失效 source_id/chunk_id 证据行"]
        D3 --> D4["若为重解析待新文档 ready 后\n异步局部刷新 stale 页面"]
    end

    subgraph Worker["Celery 异步 Auto-Wiki 任务 (sync_kb_wiki_task)"]
        W1["获取 KB 级 Wiki 锁\n防止同库并发生成冲突"] --> W2["加载 ready 文档、Graph 实体关系\n与现有 WikiPage(含 human_edited)"]
        W2 --> W3["Pass 1: 为新来源/stale 概念生成或刷新草稿\n(跳过直接覆写 human_edited 页面，仅留版本提示)"]
        W3 --> W4["Pass 2: 更新索引页、分配 3 级目录、\n计算 [[slug]] 内链与 wiki_page_evidence"]
        W4 --> W5["写入 WikiPage / WikiPageRevision /\nWikiPageEvidence 并提交事务"]
    end
```

### 4.2 前端安全渲染与人工编辑 / 版本回滚时序

```mermaid
sequenceDiagram
    participant U as "用户 (KnowledgeBase.vue)"
    participant Renderer as "chatMarkdownRenderer.ts"
    participant API as "FastAPI (/api/knowledge-bases/{kb_id}/wiki)"
    participant Store as "WikiStore (MySQL)"

    U->>API: "GET /wiki/pages & GET /wiki/pages/{id}"
    API->>Store: "校验 KB RBAC (viewer+) 并联查证据切片"
    Store-->>API: "WikiPageDetail (含 evidence_chunks, status)"
    API-->>U: "返回详情"
    U->>Renderer: "renderMarkdown(detail.content)"
    Renderer->>Renderer: "安全转换 [[slug]] -> data-wiki-slug\n+ DOMPurify 白名单清洗"
    Renderer-->>U: "安全 HTML (支持点击内链跳转)"

    opt "编辑并保存页面 (editor+)"
        U->>API: "PUT /wiki/pages/{id} {expected_version, title, content}"
        API->>Store: "校验 expected_version == page.version"
        alt "版本冲突"
            API-->>U: "409 Conflict (提示刷新最新修订)"
        else "版本一致"
            Store->>Store: "version += 1, human_edited = true,\n写入 WikiPageRevision 快照"
            API-->>U: "200 更新后 WikiPageDetail"
        end
    end
```

---

## 5. 数据结构与配置设计

> **说明**：本阶段需要新增 4 张数据库表与对应 **1 个新增 Alembic 迁移脚本**（继承当前 head `eb7b23a1319c`）。

### 5.1 数据库表结构设计（`backend/db/wiki_models.py`）

1. **`wiki_folder`（目录导航表，限深 3 级）**：
   - `id` (`String(36)` PK)
   - `knowledge_base_id` (`String(36)`, FK `knowledge_base.id` `ON DELETE CASCADE`, index)
   - `parent_id` (`String(36)`, nullable, index)
   - `name` (`String(120)`)
   - `slug` (`String(255)`)
   - `depth` (`Integer`, `1..3`)
   - 唯一约束：`uq_wiki_folder_kb_slug(knowledge_base_id, slug)`

2. **`wiki_page`（维基页面主表）**：
   - `id` (`String(36)` PK)
   - `knowledge_base_id` (`String(36)`, FK `knowledge_base.id` `ON DELETE CASCADE`, index)
   - `slug` (`String(255)`)
   - `title` (`String(512)`)
   - `page_type` (`String(32)`: `entity` | `concept` | `summary` | `index` | `synthesis` | `comparison`)
   - `summary` (`String(1000)`)
   - `content` (`Text().with_variant(LONGTEXT(), "mysql")`)
   - `version` (`Integer`, default 1)
   - `status` (`String(24)`: `draft` | `published` | `stale`)
   - `published_version` (`Integer`, nullable)
   - `human_edited` (`Boolean`, default False)
   - `last_edit_source` (`String(24)`: `pipeline` | `human` | `rollback` | `lint_fix`)
   - `folder_id` (`String(36)`, FK `wiki_folder.id` `ON DELETE SET NULL`, nullable, index)
   - `aliases` / `in_links` / `out_links` / `category_path` (`JSON`)
   - 唯一约束：`uq_wiki_page_kb_slug(knowledge_base_id, slug)`；联合索引：`ix_wiki_page_kb_status(knowledge_base_id, status)`

3. **`wiki_page_revision`（历史版本快照表）**：
   - `id` (`String(36)` PK)
   - `knowledge_base_id` (`String(36)`, FK `knowledge_base.id` `ON DELETE CASCADE`, index)
   - `page_id` (`String(36)`, FK `wiki_page.id` `ON DELETE CASCADE`, index)
   - `version` (`Integer`)
   - `title` (`String(512)`)
   - `page_type` (`String(32)`)
   - `summary` (`String(1000)`)
   - `content` (`Text().with_variant(LONGTEXT(), "mysql")`)
   - `edit_source` (`String(24)`)
   - 唯一约束：`uq_wiki_page_rev(page_id, version)`

4. **`wiki_page_evidence`（索引化证据关联表 — 核心扩展规范强制要求）**：
   - `id` (`String(36)` PK)
   - `knowledge_base_id` (`String(36)`, FK `knowledge_base.id` `ON DELETE CASCADE`, index)
   - `page_id` (`String(36)`, FK `wiki_page.id` `ON DELETE CASCADE`, index)
   - `source_id` (`String(36)`, FK `knowledge_source.id` `ON DELETE CASCADE`, index)
   - `chunk_id` (`String(36)`, FK `knowledge_chunk.id` `ON DELETE CASCADE`, index)
   - `entity_id` (`String(36)`, FK `kg_entity.id` `ON DELETE SET NULL`, nullable, index)
   - 唯一约束：`uq_wiki_ev_page_chunk(page_id, chunk_id)`
   - 联合索引：`ix_wiki_ev_kb_source(knowledge_base_id, source_id)`

### 5.2 配置与开关设计

复用已有 `Settings.kb_default_wiki_enabled: bool = False` 与 `KnowledgeBase.retrieval_config`：
```json
{
  "wiki_enabled": false,
  "wiki_granularity": "standard",
  "wiki_language": "zh-CN",
  "wiki_auto_sync": true
}
```
> 开关判定顺序：`kb.retrieval_config.get("wiki_enabled", settings.kb_default_wiki_enabled)`；默认关闭，零影响现有未开启 Wiki 的知识库。

---

## 6. 核心类、函数及接口设计

### 6.1 证据同步与标脏服务（`backend/app/services/wiki/evidence.py`）
- `mark_wiki_stale_for_source(session: Session, *, knowledge_base_id: str, source_id: str, purge_evidence: bool = True) -> list[str]`：
  - 基于 `ix_wiki_ev_kb_source` 查询所有引用该 `source_id` 的 `WikiPage.id`；
  - 将命中的 `WikiPage` 状态更新为 `"stale"`（不清空正文，保留可读缓存并向用户提示“来源文档已更新/删除，待刷新”）；
  - 当 `purge_evidence=True` 时删除指向该 `source_id` 的 `wiki_page_evidence` 行。
- `sync_page_evidence(session: Session, *, knowledge_base_id: str, page_id: str, chunk_ids: Sequence[str], entity_ids: Sequence[str] = ()) -> int`：
  - 严格在 SQL 中校验 `chunk_ids` 属于当前 `knowledge_base_id` 且 `KnowledgeSource.status == "ready"`，`entity_ids` 属于当前 `knowledge_base_id`，再幂等写入 `wiki_page_evidence`。
- `load_page_evidence_chunks(session: Session, *, knowledge_base_id: str, page_id: str) -> list[dict[str, Any]]`：
  - 联表查询 `WikiPageEvidence` + `KnowledgeChunk` + `KnowledgeSource(status == "ready")`，供详情页前端展示可核验原文出处。

### 6.2 存储与版本控制服务（`backend/app/services/wiki/store.py`）
- `create_page(...)` / `edit_page(..., expected_version)` / `publish_page(..., expected_version)` / `rollback_page(..., expected_version, target_version)` / `delete_page(...)`：
  - 写操作在更新 `WikiPage` 时自动自增 `version` 并写入 `WikiPageRevision` 快照；
  - `expected_version != page.version` 时抛出 `WikiConflictError`（API 返回 `409`）；
  - 当 `edit_source == "pipeline"` 且修改现有非空页面缩水超过阈值（如新正文长度 `< 原文 35%` 且原文 `>= 300` 字符）时触发 `WikiShrinkGuardError` 防护，防止 LLM 偶发偷懒截断覆写已有详实词条。
- `ensure_folder_chain(...)` / `move_page_to_folder(...)` / `delete_folder(...)`：强制目录最大深度 `<= 3`。

### 6.3 维基生成与局部增量刷新（`backend/app/services/wiki/generator.py` & `tasks.py`）
- `ingest_kb_wiki(session: Session, *, knowledge_base_id: str, llm: LLMProvider, source_ids: Sequence[str] | None = None, granularity: str = "standard", language: str = "zh-CN", refresh_stale_only: bool = False) -> WikiIngestStats`：
  - 获取库级互斥锁（`wiki_kb_{kb_id}`，复用 `GET_LOCK` / 进程锁模式）；
  - **Pass 1（内容与词条生成）**：结合 `KnowledgeSource(status=="ready")` 摘要与 `KgEntity`/`KgRelation`/`KgEntityEvidence` 聚合热点概念，生成/更新 `summary` 与 `concept`/`entity` 页面，并将证据写入 `wiki_page_evidence`；遇到 `human_edited == True` 的页面时跳过正文覆盖（仅刷新状态标记并保留人类修订内容）；
  - **Pass 2（目录、内链与索引收敛）**：分配 3 级目录、调用 `linkify` 注入 `[[slug]]` 双向内链与 `in_links`/`out_links`、更新全库 `index` 总览页。
- `sync_kb_wiki_task(knowledge_base_id: str, source_id: str | None = None, refresh_stale_only: bool = False)`（Celery `@shared_task`）：独立异步执行，任何异常仅记录错误日志不干扰主知识库问答与检索状态。

### 6.4 链接、健康自检与图谱（`linkify.py` / `lint.py`）
- `linkify_wiki_pages(session: Session, *, knowledge_base_id: str) -> int`：基于词条 `title`、`slug`、`aliases` 自动补全 `[[slug]]` 交叉引用并刷新 `in_links` / `out_links`。
- `compute_wiki_health(session: Session, *, knowledge_base_id: str) -> dict[str, Any]`：统计 `total_pages`、`broken_links`、`orphan_pages`、`stale_pages`、`stale_evidence`（无有效证据支撑的页面列表）。
- `repair_wiki_links(...)`：清理无效断链并重算双向链接。
- `build_wiki_graph(...)`：基于页面 `out_links`/`in_links` 返回对齐 `WikiGraphResponse` 的 `nodes` 与 `edges`。

### 6.5 API 接口与 ReAct Agent 工具扩展
- **API 路由（`backend/app/api/wiki.py`，前缀 `/api/knowledge-bases/{knowledge_base_id}/wiki`）**：
  - 读接口（`require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)`）：
    - `GET /pages`、`GET /pages/by-slug`、`GET /pages/{page_id}`、`GET /pages/{page_id}/revisions`、`GET /pages/{page_id}/diff`、`GET /folders`、`GET /lint`、`GET /graph`；
  - 写与生成接口（`require_kb_role(KbRole.owner, KbRole.editor)`）：
    - `POST /pages`、`PUT /pages/{page_id}`、`POST /pages/{page_id}/publish`、`POST /pages/{page_id}/rollback`、`DELETE /pages/{page_id}`、`POST /folders`、`PUT /move-page`、`DELETE /folders/{folder_id}`、`POST /ingest`（支持 `async_process=true` 投递 Celery 与测试同步模式）、`POST /lint/fix`。
- **ReAct Agent 只读工具预留（`backend/app/services/agent/tools.py`）**：
  - 可选注册 `kb_wiki_lookup(query_or_slug: str, top_k: int = 3)`，仅查询 `authorized_kb_ids` 下已开启 Wiki 的页面摘要与正文，并将关联 `evidence_chunks` 纳入 `CitationItem`。

### 6.6 前端契约与组件设计（`frontend/`）
- `frontend/src/utils/chatMarkdownRenderer.ts`：新增受控 `[[slug]]` 预处理/自定义 Tokenizer + `DOMPurify` 白名单校验（新增允许安全属性 `data-wiki-slug`，禁止任意外链脚本协议）。
- `frontend/src/api/wiki/index.ts`：统一对接 `/knowledge-bases/{kb_id}/wiki/*` 接口与 `frontend/src/types/api.ts` 既有类型。
- `frontend/src/views/knowledge/KnowledgeBase.vue`：增加 `wiki` 标签页并挂载 `WikiBrowser.vue`（目录树 + 词条阅读 + `[[slug]]` 点击跳转 + 证据切片溯源 + Lint 面板 + `WikiRevisionDrawer.vue` 编辑/发布/版本对比回滚）。
- `frontend/vite.config.ts`：核查 `tdesignSlimPlugin` 与 `USED_TDESIGN_ICONS`，补齐 Wiki 视图实际用到的组件或图标符号，确保构建零遗漏。

---

## 7. 与其他模块的交互方式

1. **与 Phase 2 文档入库与删除链路（`kb_pipeline.py` & `ingestion/pipeline.py`）**：
   - `delete_kb_source` 删除 `KnowledgeSource` 前调用 `mark_wiki_stale_for_source(..., purge_evidence=True)`；
   - `stage_kb_source(force_reparse=True)` 重解析触发时调用 `mark_wiki_stale_for_source(..., purge_evidence=True)`；
   - `run_kb_source_pipeline` 成功将来源置为 `ready` 后，若 KB 开启 `wiki_enabled` 且 `wiki_auto_sync=True`，异步投递 `sync_kb_wiki_task`（捕获队列异常仅打日志，绝不阻塞 `ready`）。
2. **与 Phase 4 GraphRAG（`graph_models.py`）**：
   - 词条生成直接消费 `KgEntity` / `KgRelation` / `KgEntityEvidence`；删除知识库 `delete_knowledge_base` 时因外键 `ON DELETE CASCADE`（及显式 SQL 删除兼容 SQLite）零残留清理全部 Wiki 表记录。
3. **与 Extension-1 ReAct Agent**：
   - 通过 `kb_wiki_lookup` 为多步推理提供结构化概念入口，与 `kb_hybrid_search` / `kb_graph_explore` 互补。

---

## 8. 异常处理与边界情况

| 异常场景 | 处理策略 |
| --- | --- |
| KB 未开启 `wiki_enabled` 或全局 `kb_default_wiki_enabled=False` | 入库不触发 Wiki 异步任务；手动调用 `POST /wiki/ingest` 需显式请求或明确提示开启，防止静默消耗 LLM Token |
| Celery / Redis 队列不可用导致 `sync_kb_wiki_task.delay` 失败 | 记录 `WARNING` 日志并跳过异步入队，**绝不影响 `KnowledgeSource.status == "ready"`** |
| Wiki 生成过程中 LLM 限流、超时或返回非标准格式 | 单页失败记录告警并跳过该页，不回滚已成功生成的其他页面；整库任务支持断点续跑与重试 |
| 模型生成的新内容意外大幅缩水 | `WikiShrinkGuardError` 拦截覆盖写，保留原高质量内容 |
| 自动任务遇上人工精修过的页面（`human_edited=True`） | 仅将页面标为 `stale`（附带变更来源说明），禁止直接覆写正文，防止覆盖人工编辑成果 |
| 并发编辑同一 Wiki 页面 | `expected_version != page.version` 严格返回 `409 Conflict` |
| 恶意文档内容含 `[[javascript:alert(1)]]` 或 HTML 注入 | `chatMarkdownRenderer.ts` 正则白名单 + `DOMPurify` 清洗彻底剥离危险协议与脚本标签 |
| 跨租户或无权限成员访问 Wiki 接口 | `require_kb_role` 统一返回 `403` |

---

## 9. 测试方案及验收标准

### 9.1 自动化测试清单（Zero-network，内存 SQLite + Mock LLM）
1. **`tests/test_wiki_models_and_evidence.py`（新增）**：
   - 验证 Alembic 迁移创建 4 张 Wiki 表及唯一约束/索引；
   - 验证 `wiki_page_evidence` 多文档绑定与 `mark_wiki_stale_for_source` 在 `delete_kb_source`、`force_reparse` 时精确将受影响页面置为 `stale` 并清理失效证据行（不影响无关页面）。
2. **`tests/test_wiki_store_and_generator.py`（新增）**：
   - 验证页面 CRUD、`expected_version` 乐观锁 `409` 冲突、`WikiPageRevision` 版本 Diff 与回滚、`human_edited` 页面保护、`WikiShrinkGuardError` 缩水保护与 3 级目录深度限制；
   - 验证基于 `KnowledgeChunk` + `KgEntity`/`KgRelation` 的两阶段 Wiki 生成、`[[slug]]` 双向内链与 `lint` 断链/孤儿检测修复；
   - 验证 `run_kb_source_pipeline` 在 Wiki 任务投递/生成失败时，`KnowledgeSource.status` 仍稳定推进为 `ready`。
3. **`tests/test_wiki_api_and_security.py`（新增）**：
   - 验证 `/api/knowledge-bases/{kb_id}/wiki/*` 全矩阵 RBAC（`viewer` 仅可读、跨租户/非成员 `403`、`editor`/`owner` 可编辑发布生成）；
   - 验证端到端 `ingest` → 查询详情（含 `evidence_chunks`）→ 编辑 → 发布 → 删源标脏 → `lint` 修复闭环。
4. **前端渲染安全与构建验证**：
   - 核查 `chatMarkdownRenderer.ts` 对 `[[slug]]` 与 XSS 注入样本的过滤行为；
   - 运行 `cd frontend && npm run build`（`vue-tsc -b && vite build`）确认无类型与打包报错。

### 9.2 全栈质量门禁
- `pytest --cov --cov-report=term-missing`：全部用例通过且总覆盖率 `>= 80%`；
- `ruff check .`：零错误；
- `pyrefly check`：零错误；
- `cd frontend && npm run build`：零错误通过。

---

## 10. 后续扩展方向

1. **Extension-3（外部 Connectors / MCP Server / Channels）**：外部同步数据源进入 `KnowledgeSource` 后自动纳入 `ready` → Auto-Wiki 增量刷新闭环；MCP Server 可进一步只读暴露 Wiki 词条读取工具。
2. **Wiki 增量差分重写（Section-level Patch）**：针对超长综述页，仅重生成受变动 `source_id` 影响的段落而非整篇重写，进一步降低 Token 成本。
3. **Wiki 定时巡检（Celery Beat）**：定期扫描 `stale` 页面与 `broken_links` 并生成知识库健康度周报。
