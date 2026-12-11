# Phase 2 模块开发设计文档：多知识库管理与异步增量入库流水线

> **状态**：设计待确认（编码前文档）  
> **所属阶段**：Phase 2  
> **涉及核心路径**：`backend/app/core/ports.py`、`backend/app/api/knowledge_bases.py`、`backend/app/services/ingestion/pipeline.py`、`backend/app/services/kb_pipeline.py`、`backend/app/services/knowledge_vector.py`、`backend/app/services/isolated_milvus.py`、`backend/db/knowledge_models.py`、`migrations/`

---

## 1. 模块目标与职责

### 1.1 模块目标
围绕**多知识库隔离管理**与**稳定可控的增量文档入库流水线**，打通从文档上传、安全校验与 `docparser` 解析、KB 级配置切分、按来源增量向量化入库到失败重试、重解析与删除一致性的完整链路，并完成对 Phase 1 `docparser` 的最终接线与旧解析过渡文件清理。

### 1.2 核心职责
1. **完成 Phase 1 收口接线**：将 `ingestion/pipeline.py` 与 `api/knowledge_bases.py` 统一切换到 `backend.docparser`，移除过渡残留的 `extractor.py`、`layout_grouping.py`、`weknora_reader.py`、`weknora_grpc.py` 及 `ingestion/unified_parser.py`。
2. **多知识库配置与成员管理**：完善 `KnowledgeBase` 的 `chunk_config` 校验与生效（支持 KB 覆盖全局父子切片参数）、`embedding_model_id` 变更保护、成员 RBAC（`owner`/`editor`/`viewer`）与租户隔离。
3. **修复入库状态机**：建立严格的 `pending` → `parsing` → `chunked` → `indexing` → `ready` / `failed`（及 `deleting`）阶段状态机，彻底修复原代码“未完成向量化即置 `ready`”的缺陷。
4. **按 `source_id` 增量向量化与严格代数隔离**：定义 `EmbeddingProvider` / `VectorStore` 协议端口，新增按单个 `source_id` 增量索引函数，彻底消除“每次上传对整库全量重算 Embedding”的性能与成本缺陷；修复 `active_generation == 1` 时未过滤 `generation` 的隐患。
5. **并发安全、失败重试与一致性**：引入 `source_id` 级互斥锁（MySQL `GET_LOCK` / 测试进程锁）、Celery 指数退避重试、`sources/{id}/retry` 重试接口及可靠的删除/全库 CAS `reindex`。

---

## 2. 功能需求及边界

### 2.1 本阶段包含（In Scope）
- **接线与清理**：切换入库链路至 `backend.docparser`（通过 `build_parser_config(settings, engine=...)`），清理 5 个旧解析过渡文件。
- **KB 级切分配置**：支持在创建/更新知识库时校验并存储 `chunk_config`（`parent_chunk_size`、`parent_chunk_overlap`、`child_chunk_size`、`child_chunk_overlap`），入库切分时优先读取 KB 配置，未设置则回退 `Settings` 默认值。
- **同步与真异步入库模式**：
  - `async_process=False`（默认同步）：上传接口内完成安全校验、解析、`chunk` 落库、按 `source_id` 增量向量化并推进到 `ready`；
  - `async_process=True`（真异步）：上传接口仅做安全校验、去重与源文件安全暂存（`pending`），立即提交事务并投递 Celery 任务，由 Worker 异步完成 `parsing` → `chunked` → `indexing` → `ready` 全流程，避免大 PDF 阻塞 Web 请求。
- **增量索引与重建**：
  - 单文档上传/重试：仅删除该 `source_id` 旧向量（若重解析）并增量嵌入写入当前 `kb.active_generation`；
  - 全库重建（`POST /reindex`）：使用 `next_gen = active_generation + 1` 全库增量/批量重建，CAS 提升 `active_generation` 后清理旧代数向量。
- **来源查询、详情、重试与删除**：
  - 新增 `GET /knowledge-bases/{kb_id}/sources/{source_id}`（含状态、分块数、失败阶段及可读错误信息）；
  - 新增 `POST /knowledge-bases/{kb_id}/sources/{source_id}/retry`（对 `failed` 或指定 `force_reparse=True` 的来源重新执行处理）；
  - 完善 `DELETE /sources/{source_id}`：持有 `source_lock`，先标 `deleting` 拦截并发检索，依次清理 Milvus 向量、资产目录（含暂存源文件）、图谱数据、DB 分块与来源行。
- **前端状态展示对齐**：更新 `StatusBadge.vue` 与 `DocumentListView.vue`，正确展示 `parsing`/`chunked`/`indexing`/`ready`/`failed`，支持失败重试按钮与上传后状态轮询刷新。

### 2.2 本阶段边界（Out of Scope）
- **不做 RAG + Graph 融合问答与 SSE 对话重构**（属于 Phase 3–4）。
- **暂不改造 GraphRAG 抽取逻辑与证据关联表**（Phase 2 保持原有 `kb_pipeline` 中 Graph 钩子接口可用，Phase 4 专题升级证据表与增量撤回）。
- **不做跨节点分布式存储（如 MinIO 替代本地资产）**，资产存储仍通过路径抽象落在 `kb_asset_dir/{kb_id}/{source_id}/`。

---

## 3. 整体实现思路

1. **存储/模型端口前置抽象（`backend/app/core/ports.py`）**：
   - 抽取 `EmbeddingProvider` 与 `VectorStore` 两个 Python `Protocol`，让 `OpenAICompatibleEmbeddings` 与 `IsolatedMilvusBackend` 成为标准适配器，解耦 `knowledge_vector.py` 对具体 Milvus 实现的强绑。
2. **源文档互斥锁（`source_lock`）**：
   - 借鉴旧系统验证过的并发控制经验：MySQL 环境使用会话级 `GET_LOCK("kb_source:{source_id}", 0)`，SQLite 测试环境使用进程内 `threading.Lock`。上传重处理、Celery Worker、重试和删除操作全部竞争同一把锁，冲突时：Web 接口返 `409 Conflict`，Celery Worker 自动延迟重试（`SourceBusyError`）。
3. **解决异步大文件超时与过早 `ready` 的双重问题**：
   - 旧实现的问题在于：不论同步还是异步，都在 API 请求线程里跑完解析切分且直接标 `ready`。
   - 新方案把 `ingest_kb_document` 拆为两个清晰阶段：
     - **阶段 A（`stage_source_upload`）**：SHA-256 去重与 `docparser.validator.validate_and_sniff` 前置嗅探 → 写入/复用 `KnowledgeSource(status="pending")` → 将原始上传字节安全保存为 `{asset_dir}/{kb_id}/{source_id}/_source{ext}`（受路径安全校验，API 不返回物理路径）。
     - **阶段 B（`run_source_pipeline`）**：获取 `source_lock` → `parsing`（调用 `docparser.parse_document`）→ `chunked`（保存解析图片、重写 URL/Span、按 `kb.chunk_config` 做 `chunk_parent_child_spans` 落库 `KnowledgeChunk`、可选 VLM 图片描述）→ `indexing`（调用 `index_source_vectors` 按 `source_id` 增量嵌入并写入 `active_generation`）→ 可选 Graph 钩子 → 置 `status="ready"`，更新 `chunk_count` 与 `indexed_chunk_count`。
4. **重复上传（同 KB 同 SHA-256）幂等语义**：
   - 若已存在且 `status == "ready"` 且未传 `force_reparse`：直接幂等返回现有结果；
   - 若已存在且 `status in {"pending", "parsing", "chunked", "indexing"}`：若传 `async_process=True` 可提示处理中（或返 `409` 避免并发覆盖）；
   - 若已存在且 `status == "failed"`（或 `force_reparse=True`）：清理旧切片与旧向量后重新进入流水线。
5. **修复 `knowledge_vector.py` 核心缺陷**：
   - 新增 `index_source_chunks(...)`：只查询 `source_id == target_source_id` 且 `chunk_role != "parent"` 的子块，构建 `ContextHeader + content` 嵌入文本，写入带 `generation = int(kb.active_generation or 1)` 的记录；写入前/后删除同一 `source_id` 下已作废的旧 `chunk_id`（或先 `delete_source_vectors` 再 `upsert`，确保重切片后无幽灵切片）。
   - 修复 `search_knowledge_base(...)`：永远显式设置 `filters["generation"] = generation or int(kb.active_generation or 1)`（不再跳过 `generation == 1`）。

---

## 4. 核心执行流程

### 4.1 同步 / 异步入库状态机

```mermaid
stateDiagram-v2
    [*] --> pending: 上传校验通过并落盘源文件
    pending --> parsing: 获取 source_lock 开始解析
    parsing --> chunked: docparser + 父子切片落库成功
    chunked --> indexing: 开始按 source_id 增量向量化
    indexing --> ready: 向量与可选后处理完成
    parsing --> failed: 文件损坏/格式不支持/gRPC失败
    chunked --> failed: 切分异常/DB写入失败
    indexing --> failed: Embedding/Milvus 超过重试上限
    failed --> pending: 调用 /retry 或重复上传触发重处理
    ready --> deleting: 调用 DELETE /sources/{id}
    failed --> deleting: 调用 DELETE /sources/{id}
    deleting --> [*]: 清理向量/资产/图谱/DB完毕
```

### 4.2 异步上传（`async_process=True`）时序

```mermaid
sequenceDiagram
    participant C as 前端 / 调用方
    participant API as FastAPI (/sources/upload)
    participant DB as MySQL (KnowledgeSource)
    participant MQ as Celery + Redis
    participant W as Celery Worker
    participant DP as docparser
    participant MV as IsolatedMilvus

    C->>API: POST /sources/upload?async_process=true
    API->>DP: validate_and_sniff(content, filename)
    API->>DB: 写入 Source(status=pending), 保存 _source 文件
    API->>MQ: process_kb_source_task.delay(kb_id, source_id)
    API-->>C: 201 {id, status: "pending"}

    MQ->>W: 消费任务
    W->>DB: 获取 source_lock, 置 status="parsing" (commit)
    W->>DP: parse_document(_source bytes)
    W->>DB: 保存图片资产 + 写入 KnowledgeChunk, 置 status="chunked" (commit)
    W->>DB: 置 status="indexing" (commit)
    W->>MV: 清理旧 source 向量 + 增量写入新子块向量 (generation=active_gen)
    W->>DB: 置 status="ready", error_message=null (commit)
```

---

## 5. 数据结构与数据库设计

### 5.1 `knowledge_source` 表增量字段（通过新建 Alembic 迁移添加）

| 新增字段 | 类型 | 默认值 / 约束 | 用途 |
| --- | --- | --- | --- |
| `failed_stage` | `String(24)` | `nullable=True` | 记录失败所处阶段（`parsing` / `chunked` / `indexing` / `graph`） |
| `parent_count` | `Integer` | `default=0, server_default="0"` | 父块数量，列表与详情直接可读，避免频繁 `COUNT(*)` |
| `child_count` | `Integer` | `default=0, server_default="0"` | 子块数量 |
| `indexed_chunk_count` | `Integer` | `default=0, server_default="0"` | 已成功写入 Milvus 的子块数量 |
| `parser_engine` | `String(32)` | `nullable=True` | 实际使用的解析引擎名（`builtin` / `opendataloader` / `local-pdf` 等） |
| `raw_asset_name` | `String(255)` | `nullable=True` | 暂存原始文件在资产目录下的相对文件名（仅后台重解析/重试使用，不对外暴露） |

> 注：`KnowledgeSource.status` 的 `server_default` 调整为 `"pending"`（取值集合：`pending`、`parsing`、`chunked`、`indexing`、`ready`、`failed`、`deleting`）。

### 5.2 `KnowledgeBase.chunk_config` 校验结构（JSON）

```json
{
  "parent_chunk_size": 1200,
  "parent_chunk_overlap": 0,
  "child_chunk_size": 250,
  "child_chunk_overlap": 50
}
```
约束：`200 <= parent_chunk_size <= 8000`、`0 <= parent_chunk_overlap < parent_chunk_size`、`50 <= child_chunk_size <= parent_chunk_size`、`0 <= child_chunk_overlap < child_chunk_size`。

---

## 6. 核心类、函数及接口设计

### 6.1 端口协议（`backend/app/core/ports.py`）

```python
class EmbeddingProvider(Protocol):
    def embed_documents(self, texts: Sequence[str]) -> Sequence[Sequence[float]]: ...
    def embed_query(self, text: str) -> Sequence[float]: ...

class VectorStore(Protocol):
    def ensure_collection(self) -> None: ...
    def upsert(self, *, records: Sequence[dict]) -> None: ...
    def search(self, *, vector: Sequence[float], top_k: int, filters: Mapping[str, str | int]) -> Sequence[dict]: ...
    def delete_source_vectors(self, *, knowledge_base_id: str, source_id: str) -> None: ...
    def delete_stale_generations(self, *, knowledge_base_id: str, keep_generation: int) -> None: ...
```

### 6.2 入库与增量向量核心函数

- `backend/app/services/ingestion/pipeline.py`：
  - `build_parser_config(settings, *, engine=None) -> ParserConfig`
  - `stage_kb_source(session, *, knowledge_base_id, filename, content, settings, asset_root, force_reparse=False) -> tuple[KnowledgeSource, bool]`（返回 `(source, should_process)`）
  - `parse_and_chunk_staged_source(session, *, kb, source, settings, asset_root, engine=None, vlm_fn=None) -> IngestPipelineResult`（内部依次推进 `parsing` → `chunked`）
  - `ingest_kb_document(...)`：保留供直接调用测试的同步便捷封装（支持 `kb.chunk_config` 与 `docparser`）。
- `backend/app/services/knowledge_vector.py`：
  - `index_source_chunks(session, *, knowledge_base_id, source_id, embeddings, backend, dimension, embedding_model_id, generation=None, auto_create_collection=False) -> int`
  - `index_knowledge_base(...)`：仅在全库 `reindex` 时批量索引全库 `ready` 子块。
- `backend/app/services/kb_pipeline.py`：
  - `source_lock(session, source_id)`：MySQL `GET_LOCK` / 单测进程锁上下文管理器；
  - `run_kb_source_pipeline(session, *, knowledge_base_id, source_id, settings, engine=None, vlm_fn=None) -> dict[str, Any]`：统一串起 `parsing` → `chunked` → `indexing`（按 `source_id` 增量写）→ 可选 Graph 抽取 → `ready`；
  - `process_kb_source_task`：Celery 任务，区分不可恢复错误（`InvalidDocumentError` / `UnsupportedFormatError` → 直接置 `failed` 不重试）与可恢复外部依赖错误（`RemoteParserError` / `KnowledgeEmbeddingError` / `IsolatedMilvusError` / `SourceBusyError` → 指数退避重试，超限后置 `failed`）。

### 6.3 新增 / 增强 API 接口（`backend/app/api/knowledge_bases.py`）

- `PATCH /api/knowledge-bases/{kb_id}`：增加对 `chunk_config` 的 Pydantic 字段校验（非法范围返回 `422`）。
- `GET /api/knowledge-bases/{kb_id}/sources`（`include_meta=true` 时返回 `parent_count`、`child_count`、`indexed_chunk_count`、`failed_stage`、`parser_engine`）。
- `GET /api/knowledge-bases/{kb_id}/sources/{source_id}`：单来源状态与统计详情（供前端轮询异步进度）。
- `POST /api/knowledge-bases/{kb_id}/sources/{source_id}/retry`：对 `failed`（或传入 `force_reparse=true`）的来源重新入队或同步重试。

---

## 7. 与其他模块的交互方式

1. **与 Phase 1 `docparser`**：入库服务只通过 `build_parser_config` 和 `parse_document` / `validate_and_sniff` 与 `backend.docparser` 交互，彻底消除旧 `unified_parser` / `extractor` 的耦合。
2. **与 Phase 3/4 检索与图谱**：`KnowledgeSource.status == "ready"` 与 `kb.active_generation` 是检索与图谱的唯一准入契约；处于 `pending` / `parsing` / `chunked` / `indexing` / `deleting` / `failed` 的来源一律不得进入向量召回结果。
3. **与前端 `DocumentListView.vue`**：异步上传后若状态非终态（`ready`/`failed`），前端按短间隔轮询 `GET /sources`（或单条 `GET /sources/{id}`）直到终态；失败行展示 `failed_stage` 与重试按钮。

---

## 8. 异常处理与边界情况

| 异常场景 | 处理策略 |
| --- | --- |
| 并发上传/重试/删除同一 `source_id` | `source_lock` 立即拒绝第二位竞争者：HTTP 入口返回 `409 Conflict`；Celery Worker 捕获 `SourceBusyError` 后延后 10s 重试 |
| `async_process=True` 且 Redis/Broker 不可用 | 投递 `.delay()` 失败时把 `source.status` 置为 `failed`（`failed_stage="queue"`，保留已落盘源文件），提示用户可通过 `/retry` 重试，不吞异常也不留孤儿 `pending` |
| Embedding 维度与 `kb` / `settings.embedding_dim` 不匹配 | 在写入前即校验向量长度与有限浮点数，抛 `KnowledgeVectorError`，禁止污染 Milvus collection |
| 单文档向量索引中途失败后重试 | 重试前先调用 `backend.delete_source_vectors` 清理该 `source_id` 半成品向量再重写入，保证幂等 |
| 删除文档时 Milvus 暂时不可达 | 记录错误日志或标记失败并阻止删库造成幽灵向量？策略：若 Milvus 服务配置存在且删除报错（非 collection 不存在），抛出 `502` 保留记录以允许重新删库对账，避免静默泄露；collection 尚未创建时视为无向量可安全继续删库 |
| 原始源文件丢失时调用 `/retry` | 若存在 `chunked` 状态的已有 `KnowledgeChunk`，`failed_stage == "indexing"` 可跳过重新解析直接从 `indexing` 阶段恢复；若无切片且源文件不存在则报 `422` |

---

## 9. 测试方案及验收标准

### 9.1 自动化测试清单（均不依赖真实 MySQL / Redis / Milvus / LLM）
1. **`tests/test_kb_chunk_config_and_ports.py`**：
   - 测试 `KnowledgeBase` 的 `chunk_config` 合法校验与非法边界拦截（`422`）；
   - 测试 KB 级 `chunk_config` 真正覆盖全局 `Settings` 切分粒度；
   - 验证 `docparser` 接线后，旧 `extractor`/`unified_parser` 等文件已从代码库彻底清理无残留导入。
2. **`tests/test_kb_ingestion_pipeline.py`**：
   - 测试同步上传：验证 `parsing -> chunked -> indexing -> ready` 推进、`parent_count`/`child_count`/`indexed_chunk_count` 准确落库、图片资产 URL 鉴权访问与防路径穿越；
   - 测试**增量向量化**：同一 KB 先后上传文档 A、文档 B，验证上传 B 时 `FakeEmbeddings.embed_documents` **仅收到 B 的子块**，不会重嵌入 A！
   - 测试 `active_generation == 1` 与 `> 1` 时检索均强制携带 `generation` 过滤；
   - 测试 `async_process=True`：上传返回 `status="pending"`（绝不是 `ready`），Mock Worker 执行 `process_kb_source_task` 后流转至 `ready`；
   - 测试失败状态与重试：模拟 Embedding 失败 → `status="failed"`, `failed_stage="indexing"` → 修复后调用 `/retry` 从 `chunked` 恢复至 `ready`。
3. **`tests/test_kb_concurrency_and_consistency.py`**：
   - 测试 `source_lock` 并发冲突拦截；
   - 测试删除来源后 DB `KnowledgeSource`/`KnowledgeChunk`、本地资产目录与 FakeMilvus 向量同步清理；
   - 测试 `POST /reindex` CAS 递增 `active_generation` 并清理旧代数向量；
   - 测试 Alembic 新迁移在临时 SQLite 上 `upgrade head` 与 `downgrade` 正常。

### 9.2 质量门禁
- `pytest -v` 100% 通过；
- `ruff check .` 零错误；
- `pyrefly check` 零错误；
- `frontend`: `npm run build` 成功。

---

## 10. 后续扩展方向

1. **批量异步上传与 SSE/WebSocket 任务进度推送**：在 `POST /sources/upload` 基础上扩展批量上传与实时进度事件流，替换前端短轮询。
2. **断点分批向量检查点（大文档超千切片）**：对于单文档数千子块场景，复用旧 `vector_store.py` 按批次提交进度的思路扩展 `indexed_chunk_count` 分批检查点。
3. **周期性对账任务（Celery Beat）**：定时扫描孤立向量与超时卡死在 `parsing`/`indexing` 的异常任务。
