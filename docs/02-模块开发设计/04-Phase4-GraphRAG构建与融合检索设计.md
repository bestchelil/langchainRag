# Phase 4 模块开发设计文档：GraphRAG 构建与 RAG + Graph 融合检索

> **状态**：已完成并验证  
> **所属阶段**：Phase 4  
> **涉及核心路径**：`backend/app/core/ports.py`、`backend/db/graph_models.py`、`backend/db/knowledge_models.py`、`backend/db/chat_models.py`、`migrations/`、`backend/app/services/graph_rag/`、`backend/app/services/kb_pipeline.py`、`backend/app/services/ingestion/pipeline.py`、`backend/app/services/retrieval/`、`backend/app/services/qa/qa_service.py`、`backend/app/api/graph.py`、`backend/app/api/knowledge_bases.py`、`backend/app/api/chat.py`、`frontend/src/views/knowledge/components/GraphExplorerView.vue`、`frontend/src/views/knowledge/components/DocumentListView.vue`、`frontend/src/components/ChatReferencesDrawer.vue`、`frontend/src/views/chat/`、`frontend/src/types/api.ts`、`frontend/src/api/`

---

## 1. 模块目标与职责

### 1.1 模块目标
在 Phase 3 已闭环的多知识库混合检索与流式 RAG 问答基础上，补齐 **GraphRAG 知识图谱构建、索引级增量维护与 RAG + Graph 联合融合检索** 能力，解决当前系统存在的 **P6（前后端图谱数据结构不匹配）** 与 **P7（图谱单文档撤回依赖 JSON 全表扫描且关系缺乏多切片证据关联）** 问题，实现“原文父块（75%–80%）+ 图谱三元组摘要（20%–25%）”双轨上下文协同推理，以及前端图谱探索与问答引用双溯源展示。

### 1.2 核心职责
1. **补齐图谱存储端口与证据关联表**：
   - 在 `backend/app/core/ports.py` 新增 `GraphStore` 协议及标准子图数据结构；
   - 在 `backend/db/graph_models.py` 新增 `KgEntityEvidence`（`kg_entity_evidence`）与 `KgRelationEvidence`（`kg_relation_evidence`）两张索引化证据关联表，在 `knowledge_source` 增加 `graph_status` 字段（解耦 RAG 向量就绪与图谱构建状态），在 `chat_message` 增加可空 `graph_triples` 字段（持久化问答图谱溯源），并生成对应 Alembic 迁移脚本。
2. **改造 `graph_rag/extractor.py` 与 `graph_rag/retriever.py`**：
   - 实现基于 `GraphStore` 协议的 `MySQLGraphStore`；
   - 抽取阶段将实体与关系的多切片证据写入 `kg_entity_evidence` / `kg_relation_evidence`，并基于证据表统计共现频次计算 PMI + Strength 混合权重；
   - 删除或重解析单文档时，通过 `(knowledge_base_id, source_id)` 联合索引精确剥离证据并清理零支撑孤立实体/关系，实现 **单文档零残留撤回**；
   - 检索阶段支持基于索引证据表的 k-hop BFS 受控子图遍历与跨库/同库 `status == "ready"` 权威切片回捞。
3. **实现 `HybridGraphRetriever` 与双轨上下文预算**：
   - 联合执行 **RAG 支路（Dense + BM25 + RRF）** 与 **Graph 支路（查询实体识别 + k-hop 子图 + 证据切片回捞）**；
   - 将图谱回捞切片纳入 SQL 权威回表校验与统一 Reranker 精排池，再按 **75%–80% 原文父块 + 20%–25% 图谱摘要**（默认 `78% / 22%`，图谱未命中或空闲配额自动反哺原文）组装双轨上下文；
   - 填充 Phase 3 预留的 `EvidenceBundle.graph_triples` 与 `EvidenceBundle.graph_summary`，并无缝接入 `KnowledgeQAService` 与 `/api/chat`。
4. **修复前后端图谱契约并对齐可视化与对话引用展示**：
   - 统一 `GET /api/knowledge-bases/{kb_id}/graph` 与 `POST /api/knowledge-bases/{kb_id}/graph-search` 返回结构（`entities` + `relations` 携带 `source_entity_id`/`target_entity_id`/`relation_type`）；
   - 修复 `GraphExplorerView.vue` 无法渲染总览图谱及检索连线丢失的问题，补全统计信息、边标签、关联原文切片预览与文档图谱状态展示；
   - 升级 `/api/chat` SSE `done` / `citation` 载荷与 `ChatReferencesDrawer.vue`，支持“原文检索出处 + 知识图谱关联三元组”双栏溯源。

---

## 2. 功能需求及边界

### 2.1 本阶段包含（In Scope）
- **核心端口与存储实现**：
  - `backend/app/core/ports.py` 新增 `GraphStore` 协议（含单切片图谱落库、单文档证据撤回、全库图谱清空、k-hop 子图查询、图谱总览查询）；
  - `backend/app/services/graph_rag/store.py` 实现 `MySQLGraphStore`（兼容 MySQL 8.0 与测试环境 SQLite）。
- **数据库模型与迁移**：
  - `kg_entity_evidence`、`kg_relation_evidence` 表及 `(knowledge_base_id, source_id)`、`(chunk_id)` 索引和唯一约束；
  - `knowledge_source.graph_status`（`none` / `pending` / `building` / `ready` / `failed`）与 `graph_error`；
  - `chat_message.graph_triples`（可空 JSON 列，存放助手消息用到的图谱三元组）；
  - 对应 Alembic 迁移脚本与 `tests/test_migrations.py` 表校验更新。
- **抽取、撤回与流水线集成**：
  - `extract_source_graph` 支持幂等增量抽取（重抽前自动先清理同一 `source_id` 旧证据）；
  - `delete_source_graph` 走索引 SQL 精准撤回单文档证据，支持多文档共享实体/关系的引用计数剥离与零残留清理；
  - `ingestion/pipeline.py` 在 `force_reparse` / 重试删除旧切片前自动调用 `delete_source_graph` 防止悬空证据；
  - `kb_pipeline.py` 接入 `graph_status` 状态流转，图谱 LLM 异常时标记 `graph_status="failed"` 而**不阻断 RAG 向量 `ready` 主链路**；新增 Celery 异步全库图谱重建任务供大库使用（同步/异步可选）。
- **RAG + Graph 融合检索与问答**：
  - `backend/app/services/retrieval/graph_retriever.py`（及在 `retrieval/__init__.py` 导出）实现 `HybridGraphRetriever`；
  - `backend/app/services/retrieval/budget.py` 新增双轨预算分配与 `build_graph_summary(...)` 格式化函数；
  - `KnowledgeQAService`（`/api/chat`）默认装配 `HybridGraphRetriever`，并在 `done` 事件与 `ChatMessage.graph_triples` 中输出图谱三元组溯源。
- **API 契约修复与前端升级**：
  - 修复 `GET /graph` 与 `POST /graph-search` 返回字段不匹配问题（P6）；
  - `GET /sources` / `GET /sources/{id}` 增加 `graph_status` 与 `graph_error` 返回；
  - 前端 `GraphExplorerView.vue`、`DocumentListView.vue`、`ChatReferencesDrawer.vue`、`chat/index.vue`、`streame.ts`、`types/api.ts` 同步更新。

### 2.2 本阶段边界（Out of Scope）
- **不引入独立图数据库（Neo4j / NebulaGraph）**：第一阶段坚持 MySQL 邻接表 + 证据表实现 `GraphStore` 协议，共享本地事务；`GraphStore` 协议为未来替换外部图库保留边界。
- **不做多知识库跨库串联建边**：图谱实体与关系严格按 `knowledge_base_id` 隔离抽取与存储；当会话同时绑定多个 KB 时，分别在各 KB 内执行子图查询后在应用层聚合摘要与证据切片，禁止跨 KB 合并实体节点。
- **不做全量社区发现（Leiden Global Search）与 `react` Agent 工具调用**：全局摘要社区聚类与 ReAct 原生 Tool Calling 留待 Phase 5 / 二期扩展。
- **不做历史旧数据自动回填脚本强制迁移**：对于此前版本遗留在 `kg_entity.source_chunk_ids` / `kg_relation.source_chunk_id` 但缺少证据表记录的老数据，建议通过「重建图谱」重抽，同时在撤回与查询层保留对旧字段的轻量兼容防御，避免现有历史测试失败。

---

## 3. 整体实现思路

1. **为什么必须用独立证据表（`kg_entity_evidence` / `kg_relation_evidence`）替换 JSON 与单值列？**
   - **旧实现 P7 的两个致命缺陷**：
     1. `KgEntity.source_chunk_ids` 是 JSON 数组，SQL 无法直接按 `source_id` 或 `chunk_id` 建常规 B-Tree 索引；删除一个文档必须 `SELECT * FROM kg_entity WHERE knowledge_base_id = ...` 加载整库实体并在 Python 中线性扫描。
     2. `KgRelation.source_chunk_id` 是**单值列**。当文档 A 和文档 B 的切片都抽出了同一个三元组 `(FastAPI, 依赖, Pydantic)` 时，`_upsert_relation` 只保留文档 A 的 `chunk_id` 而丢弃文档 B 的证据。结果是：删除文档 A 时整条边被误删（文档 B 证据丢失）；删除文档 B 时这条边却因为 `source_chunk_id` 指向 A 而无法被发现或统计。
   - **解决方案**：引入 `kg_entity_evidence` 与 `kg_relation_evidence`，把“图谱结构（节点/边）”与“文档切片证据（source_id/chunk_id）”拆为多对多关系，并建立 `(knowledge_base_id, source_id)` 联合索引。删除或重解析单文档时，只需两条索引查询/删除即可精准剥离该 `source_id` 的证据，并仅删除剩余证据数为 0 的实体与关系，真正做到 **O(单文档关联量) 复杂度与零残留撤回**。

2. **为什么图谱构建状态（`graph_status`）要与文档向量状态（`status`）解耦？**
   - 图谱抽取需要对每个切片调用 2 次 LLM（实体抽取 + 关系抽取），耗时远高于 Embedding，且容易受大模型 RPM/TPM 限流或个别切片非标准 JSON 影响。
   - 若图谱抽取失败就把 `KnowledgeSource.status` 置为 `failed`，会导致该文档连已经向量化成功的普通 RAG 检索都无法使用（因为检索强制要求 `status == "ready"`）。
   - 通过引入独立的 `graph_status`（`none` / `pending` / `building` / `ready` / `failed`），只要向量索引完成，`status` 即推进为 `ready`，RAG 立即可用；若图谱抽取失败，仅标记 `graph_status = "failed"`，用户可独立触发重试或全库图谱重建。

3. **为什么 `HybridGraphRetriever` 要把 Graph 回捞切片送入统一 Rerank，而不是直接强塞进 Prompt？**
   - 图谱 k-hop 遍历的优势是发现**跨段落、跨文档的多跳实体关联**，但实体名称匹配和邻接扩展往往带回一批“包含同名词但主题偏离原问题”的边缘切片，若不经精排直接喂给 LLM 会引入噪声并挤占原文预算。
   - 因此，我们让 Graph 支路返回的 `source_chunk_ids` 先经过 **SQL 权威回表校验（确保属于目标 KB 且 `status == "ready"`）**，再与 RAG 支路（Dense + BM25）的候选切片合并去重，**一起送入 `RerankerProvider`（Cross-Encoder / 词级 MMR）按与当前问题的相关性统一排序**。既保留了 Graph 的跨跳召回增益，又通过 Reranker 守住了语义相关性底线。

4. **为什么要做“75%–80% 原文父块 + 20%–25% 图谱摘要”的双轨动态预算分配？**
   - 如果不限制图谱文本长度，k-hop 产出的数十条三元组可能占满一半以上上下文，挤掉最核心的原文依据，导致大模型脱离原文证据产生幻觉；反之如果不分配专用预算，先装满的原文父块又会把图谱关系挤出窗口。
   - 因此按总 `budget_chars`（默认 4000 字符）切分双轨预算：**图谱摘要上限占 22%（落在 20%–25% 区间）**，且实行**“按需占用、余量反哺”**机制：先格式化受控图谱摘要，若实际字符数小于图谱配额（或图谱为空），未消耗的字符立即归还给原文父块配额（原文基础占 78%，最高可达 100%），最大化每一字符的信息密度。

5. **为什么同时修 `GET /graph` 与 `POST /graph-search` 的字段契约（P6）？**
   - 经代码核查，不仅 `GET /graph` 返回 `nodes/edges` 而前端期待 `entities/relations`（P6），而且 `POST /graph-search` 返回的边中只有 `source/target`（实体名称）和 `relation`，缺失前端画布连线依赖的 `source_entity_id`、`target_entity_id`、`relation_type`，导致前端检索子图时“节点能画出来、连线全消失”。
   - 在 Phase 4 一次性将两者的响应结构统一为规范的 `entities` + `relations` 契约，前端总览视图与检索视图共用一套渲染模型，彻底根治不匹配问题。

---

## 4. 核心执行流程

### 4.1 图谱增量抽取与单文档零残留撤回流程

```mermaid
flowchart TD
    subgraph Ingest["增量抽取 / 重解析路径"]
        I1["文档进入 graph 阶段或 force_reparse"] --> I2["先调用 delete_source_graph\n清理该 source_id 历史证据"]
        I2 --> I3["置 graph_status = building\n遍历非 parent 子块"]
        I3 --> I4["两阶段 LLM 抽取:\n1. EntityTypes 实体抽取\n2. 实体约束关系抽取"]
        I4 --> I5["写入/更新 KgEntity & KgRelation\n并写入 kg_entity_evidence / kg_relation_evidence"]
        I5 --> I6["基于证据表计算节点频次与 PMI+Strength 权重"]
        I6 --> I7{"抽取过程是否有致命异常?"}
        I7 -- "否" --> I8["graph_status = ready\n(source.status 保持 ready)"]
        I7 -- "是" --> I9["记录 graph_error\ngraph_status = failed (不阻塞 RAG)"]
    end

    subgraph Retract["单文档零残留撤回路径 (delete_source_graph)"]
        R1["输入: knowledge_base_id, source_id"] --> R2["按联合索引查询受影响的\nentity_ids 与 relation_ids"]
        R2 --> R3["DELETE FROM kg_relation_evidence\nWHERE kb_id & source_id"]
        R3 --> R4["对受影响 relation_ids 查剩余证据数\n删除剩余证据 = 0 的 KgRelation"]
        R4 --> R5["DELETE FROM kg_entity_evidence\nWHERE kb_id & source_id"]
        R5 --> R6["对受影响 entity_ids 检查:\n无剩余证据 AND 无任何关联边 -> 删除 KgEntity"]
    end
```

### 4.2 RAG + Graph 融合检索与双轨上下文组装流程（`HybridGraphRetriever.retrieve`）

```mermaid
flowchart TD
    Q["输入: query, knowledge_base_ids, options"] --> KB["加载目标 KBs\n解析 retrieval_config (graph_enabled, graph_hops 等)"]
    KB --> RAG["RAG 支路 (所有目标 KB):\nDense + BM25 召回 -> 批量 SQL 校验 -> 单库 RRF"]
    KB --> CheckG{"存在开启 Graph 的 KB?"}
    CheckG -- "否" --> MergeOnly["仅保留 RAG 候选集"]
    CheckG -- "是" --> ExtQ["extract_query_entities(query)\n识别实体词 / 专有名词 / 中文分词"]
    ExtQ --> SubG["逐库调用 GraphStore.search_subgraph\n(k-hop BFS, 节点/边/切片上限受控)"]
    SubG --> GVerify["对图谱返回的 chunk_ids 做批量 SQL 权威校验\n(仅放行 status==ready 且归属当前 KB 的子块)"]
    GVerify --> Fuse["合并 RAG 候选与 Graph 回捞切片\n(双路同时命中则累加融合标识与加权分)"]
    RAG --> Fuse
    MergeOnly --> Rerank
    Fuse --> Rerank["统一 Reranker 精排 (Cross-Encoder / 词级 MMR)\n截断 Top-K EvidenceChunk"]
    Rerank --> Expand["expand_parents 按 parent_id 去重回填父块"]
    Expand --> DualBudget{"存在有效 graph_triples?"}
    DualBudget -- "否" --> TextFull["100% budget_chars 分配给原文父块"]
    DualBudget -- "是" --> Split["切分双轨预算:\n1. 图谱配额 = 22% (20%~25%)\n2. 生成紧凑 graph_summary (<= 图谱配额)\n3. 原文配额 = 总预算 - graph_summary 实际占用 (75%~80%+)"]
    TextFull --> Out["输出 EvidenceBundle\n(context_blocks, citations, graph_triples, graph_summary, retrieval_meta)"]
    Split --> Out
```

### 4.3 `/api/chat` RAG + Graph 流式问答与双溯源时序

```mermaid
sequenceDiagram
    participant U as 前端 (chat/index.vue)
    participant API as FastAPI (/api/chat)
    participant QA as KnowledgeQAService
    participant HGR as HybridGraphRetriever
    participant LLM as LLMProvider

    U->>API: POST /sessions/{id}/messages {content}
    API->>QA: stream_answer(query, kb_ids, history)
    QA->>HGR: retrieve(query, kb_ids)
    HGR-->>QA: EvidenceBundle (context_blocks + graph_triples + graph_summary + citations)
    QA-->>API: yield event: citation (逐条推送文档出处)
    QA->>LLM: stream(Prompt含【检索到的文档片段】+【知识图谱关联信息】)
    loop Token 流
        LLM-->>API: delta
        API-->>U: event: token {delta}
    end
    QA-->>API: yield event: done {answer, citations, graph_triples, retrieval_meta}
    API->>API: 持久化 ChatMessage (content, citations, graph_triples)
    API-->>U: event: done
    U->>U: 渲染回答 + 引用标签 + 抽屉双溯源(切片 & 图谱三元组)
```

---

## 5. 数据结构与数据库设计

### 5.1 新增与扩展数据库表结构（`backend/db/` & Alembic 迁移）

#### 5.1.1 `kg_entity_evidence`（实体-切片证据关联表）
| 字段名 | 类型 | 约束与索引 | 说明 |
| --- | --- | --- | --- |
| `id` | `String(36)` | PK | 主键 UUID |
| `knowledge_base_id` | `String(36)` | FK(`knowledge_base.id`, CASCADE), `INDEX`, NOT NULL | 所属知识库 ID |
| `entity_id` | `String(36)` | FK(`kg_entity.id`, CASCADE), `INDEX`, NOT NULL | 关联实体 ID |
| `source_id` | `String(36)` | FK(`knowledge_source.id`, CASCADE), `INDEX`, NOT NULL | 来源文档 ID |
| `chunk_id` | `String(36)` | FK(`knowledge_chunk.id`, CASCADE), `INDEX`, NOT NULL | 支撑切片 ID |
| `created_at` / `updated_at` | `DateTime(timezone=True)` | NOT NULL | `TimestampMixin` |

- 唯一约束：`uq_kg_entity_ev_entity_chunk (entity_id, chunk_id)`
- 联合索引：`ix_kg_entity_ev_kb_source (knowledge_base_id, source_id)`

#### 5.1.2 `kg_relation_evidence`（关系-切片证据关联表）
| 字段名 | 类型 | 约束与索引 | 说明 |
| --- | --- | --- | --- |
| `id` | `String(36)` | PK | 主键 UUID |
| `knowledge_base_id` | `String(36)` | FK(`knowledge_base.id`, CASCADE), `INDEX`, NOT NULL | 所属知识库 ID |
| `relation_id` | `String(36)` | FK(`kg_relation.id`, CASCADE), `INDEX`, NOT NULL | 关联关系 ID |
| `source_id` | `String(36)` | FK(`knowledge_source.id`, CASCADE), `INDEX`, NOT NULL | 来源文档 ID |
| `chunk_id` | `String(36)` | FK(`knowledge_chunk.id`, CASCADE), `INDEX`, NOT NULL | 支撑切片 ID |
| `created_at` / `updated_at` | `DateTime(timezone=True)` | NOT NULL | `TimestampMixin` |

- 唯一约束：`uq_kg_rel_ev_rel_chunk (relation_id, chunk_id)`
- 联合索引：`ix_kg_rel_ev_kb_source (knowledge_base_id, source_id)`

#### 5.1.3 既有表增量列
| 表名 | 新增列 | 类型与默认值 | 说明 |
| --- | --- | --- | --- |
| `knowledge_source` | `graph_status` | `String(20)`, NOT NULL, `server_default="none"` | 图谱状态：`none` / `pending` / `building` / `ready` / `failed` |
| `knowledge_source` | `graph_error` | `Text`, nullable=True | 图谱抽取失败时的可读错误摘要 |
| `chat_message` | `graph_triples` | `JSON`, nullable=True | 该条助手回答引用的图谱三元组列表 |

> **说明**：`kg_entity.source_chunk_ids` 与 `kg_relation.source_chunk_id` 暂保留以兼容历史迁移过渡期，不再作为权威查询或撤回依据。

### 5.2 内存数据契约与 API 响应契约

#### 5.2.1 `EvidenceChunk` & `EvidenceBundle`（`backend/app/services/retrieval/models.py`）
- `EvidenceChunk` 新增可选字段（均带默认值，向后兼容 Phase 3）：
  - `retrieval_channels: list[str] = field(default_factory=list)`（如 `["dense", "sparse", "graph"]`）
  - `graph_score: float | None = None`
- `CitationItem` 新增可选字段（仅在非空/开启时序列化到 JSON）：
  - `retrieval_channels: list[str] = field(default_factory=list)`
  - `graph_score: float | None = None`
- `RetrievalOptions` 新增可选覆盖开关：
  - `graph_enabled: bool | None = None`
  - `graph_hops: int | None = None`
  - `graph_budget_ratio: float | None = None`
- `EvidenceBundle.graph_triples` 标准元素结构：
  ```json
  {
    "id": "rel-uuid",
    "knowledge_base_id": "kb-uuid",
    "source": "HybridGraphRetriever",
    "relation": "依赖",
    "target": "MySQLGraphStore",
    "weight": 8.4,
    "source_entity_id": "ent-1",
    "target_entity_id": "ent-2",
    "source_chunk_ids": ["chunk-1"]
  }
  ```

#### 5.2.2 图谱 API 统一契约（修复 P6）
`GET /api/knowledge-bases/{kb_id}/graph` 与 `POST /api/knowledge-bases/{kb_id}/graph-search` 统一返回以下规范节点与边格式：
- `entities`: `list[{id, name, entity_type, description, degree, source_chunk_count}]`（`graph-search` 附带 `source_chunk_ids`）
- `relations`: `list[{id, source_entity_id, target_entity_id, source_name, target_name, relation_type, weight}]`
- `GET /graph` 附带 `stats: {total_entities, total_relations}`；`POST /graph-search` 附带 `source_chunks` 与 `meta`。

---

## 6. 核心类、函数及接口设计

### 6.1 端口协议扩展（`backend/app/core/ports.py`）
```python
class GraphStore(Protocol):
    """知识图谱存储与子图检索协议（支持 MySQL 邻接表或未来图数据库实现）。"""

    def save_chunk_graph(
        self,
        *,
        knowledge_base_id: str,
        source_id: str,
        chunk_id: str,
        entities: Sequence[Mapping[str, Any]],
        relations: Sequence[Mapping[str, Any]],
    ) -> dict[str, int]: ...

    def delete_source_graph(
        self,
        *,
        knowledge_base_id: str,
        source_id: str,
    ) -> dict[str, int]: ...

    def clear_kb_graph(self, *, knowledge_base_id: str) -> None: ...

    def search_subgraph(
        self,
        *,
        knowledge_base_id: str,
        query_terms: Sequence[str],
        hops: int = 2,
        limit: int = 20,
        max_relations: int = 50,
        max_source_chunks: int = 20,
    ) -> dict[str, Any]: ...

    def get_overview(
        self,
        *,
        knowledge_base_id: str,
        query: str | None = None,
        limit: int = 80,
        max_relations: int = 200,
    ) -> dict[str, Any]: ...
```

### 6.2 `MySQLGraphStore` 与 `graph_rag` 模块（`backend/app/services/graph_rag/`）
- **`store.py`**：`MySQLGraphStore` 实现 `GraphStore` 协议：
  - `save_chunk_graph`：按 `(knowledge_base_id, name)` `upsert` `KgEntity` 并幂等写入 `KgEntityEvidence`；查询两端实体的证据计数计算 PMI（`5.0 + log2(1 + 1 / (count_a * count_b))`）并与 `strength` 加权得到边权 `weight`；`upsert` `KgRelation` 并幂等写入 `KgRelationEvidence`。
  - `delete_source_graph`：通过 `ix_kg_entity_ev_kb_source` 与 `ix_kg_rel_ev_kb_source` 精准查出受影响 ID，先删 `kg_relation_evidence` 并清理无剩余证据的关系，再删 `kg_entity_evidence` 并清理“无剩余证据且无关联边”的实体。
  - `search_subgraph`：匹配种子实体 → 受控 BFS `hops` 扩展（按 `weight.desc()` 优先，受 `limit` / `max_relations` 约束并记录截断原因）→ 从 `kg_entity_evidence` 与 `kg_relation_evidence` 批量收集 `chunk_id` 并通过 `KnowledgeChunk JOIN KnowledgeSource (status == "ready")` 权威回表校验。
  - `get_overview`：基于 `kg_entity_evidence` 统计 `source_chunk_count`（`GROUP BY entity_id`），返回前端规范格式 `entities`、`relations`、`stats`。
- **`extractor.py`**：保留 `extract_graph_two_stage`、`extract_source_graph`、`delete_source_graph`、`rebuild_kb_graph` 等对外函数，内部委托 `MySQLGraphStore` 执行落库与撤回；`extract_source_graph` 在抽取前自动调用 `delete_source_graph` 确保单文档重抽幂等；同时兼容 `source_id` 自动从 `KnowledgeChunk.source_id` 解析，保持旧调用签名不破坏。
- **`retriever.py`**：`graph_search` 内部委托 `MySQLGraphStore.search_subgraph` 并组装 `GraphSearchResult`（确保 `relations` 同时包含 `source_entity_id`、`target_entity_id`、`source_name`、`target_name`、`relation_type`、`weight`），`get_kb_graph_overview` 委托 `MySQLGraphStore.get_overview`。

### 6.3 双轨预算与 `HybridGraphRetriever`（`backend/app/services/retrieval/`）
- **`budget.py` 新增**：
  - `allocate_dual_track_budget(*, total_budget_chars: int, has_graph: bool, graph_budget_ratio: float = 0.22) -> tuple[int, int]`：当 `has_graph=True` 时，将 `graph_budget_ratio` 钳位在 `[0.20, 0.25]`，返回 `(text_budget_chars, graph_budget_chars)`；无图谱时返回 `(total_budget_chars, 0)`。
  - `build_graph_summary(triples: Sequence[Mapping[str, Any]], *, max_chars: int) -> tuple[str, list[dict[str, Any]], int]`：按 `weight` 降序去重格式化三元组（如 `- [实体A] —(关系)→ [实体B] (权重 8.4)`），严格截断在 `max_chars` 内，返回 `(summary_text, selected_triples, used_chars)`。
- **`graph_retriever.py`**：`HybridGraphRetriever(KnowledgeRetriever)`（或组合 `KnowledgeRetriever` 与 `GraphStore`）：
  - `__init__(..., graph_store: GraphStore | None = None, entity_llm: LLMProvider | None = None)`
  - `retrieve(self, *, query: str, knowledge_base_ids: Sequence[str], options: RetrievalOptions | None = None) -> EvidenceBundle`：
    1. 复用父类的 KB 校验与 RAG 支路（Dense + BM25 + 批量 SQL 校验 + RRF）产出 `rag_candidates`；
    2. 对开启 `graph_enabled` 的 KB 调用 `extract_query_entities(clean_query, invoke_fn=...)` 与 `graph_store.search_subgraph(...)`，汇集 `all_graph_triples` 与 `graph_chunk_ids`；
    3. 对 `graph_chunk_ids` 按 KB 执行批量 SQL 权威回表校验（`KnowledgeSource.status == "ready"`、排除 `parent` 仅以叶子/子块进入精排池，若误关联父块则回溯首条子块或过滤），将新切片以图谱召回分并入 `pooled_candidates`，对已存在切片叠加 `graph_score` 与 `"graph"` 通道标记；
    4. 统一通过 `RerankerProvider.rerank` 精排 Top-K，生成 `evidence_chunks`；
    5. 调用 `expand_parents` 生成 `parent_groups`；
    6. **双轨动态预算**：若有 `all_graph_triples`，先以 `graph_budget`（20%–25%）生成 `graph_summary` 与精选 `selected_triples`，再将**剩余全部字符预算**（`total_budget_chars - graph_used_chars`，至少占 75%–80%）交给 `merge_with_budget` 组装原文 `context_blocks`；
    7. 返回填充好 `graph_triples`、`graph_summary` 与 `retrieval_meta`（含 `graph_enabled_kbs`、`graph_hit_count`、`budget_allocation`）的 `EvidenceBundle`。

### 6.4 问答与入库流水线集成（`kb_pipeline.py`、`qa_service.py`、`api/`）
- **`kb_pipeline.py` & `ingestion/pipeline.py`**：
  - `stage_kb_source` 与 `parse_and_chunk_staged_source` 在执行 `DELETE FROM knowledge_chunk` 前，先调 `delete_source_graph(session, knowledge_base_id=..., source_id=...)` 撤回旧图谱证据；
  - `run_kb_source_pipeline`：向量化完成后，若开启图谱且配置 LLM，设置 `source.graph_status = "building"`，执行 `extract_source_graph`；成功置 `graph_status = "ready"`，异常捕获后置 `graph_status = "failed"`、`graph_error = summary` 并记录告警，**不回滚、不阻断 `source.status = "ready"`**；
  - 新增 `rebuild_kb_graph_task` Celery 异步任务，支持异步重建请求（`POST /graph/rebuild?async_process=true` 可选支持，默认同步兼容旧契约）。
- **`qa_service.py` & `api/chat.py`**：
  - `build_rag_messages` 保留并优化【知识图谱关联信息】段，在系统提示词明确指导模型：以原文片段为准绳，结合知识图谱关联信息进行多跳关系综合，不得编造不存在的实体或文档出处；
  - `KnowledgeQAService.stream_answer` 在 `done` 事件中增加 `"graph_triples": bundle.graph_triples` 与 `"graph_summary": bundle.graph_summary`；
  - `api/chat.py` 的 `get_qa_service` 默认构造 `HybridGraphRetriever(..., graph_store=MySQLGraphStore(session))`；当 `final_done` 落库 `ChatMessage` 时同步保存 `graph_triples=list(final_done.get("graph_triples") or [])`，并在 `GET /sessions/{id}/messages` 返回 `graph_triples`。

---

## 7. 与其他模块的交互方式

1. **与 Phase 2 文档入库/删除/重解析流水线**：
   - `delete_kb_source`、`stage_kb_source(force_reparse=True)`、`parse_and_chunk_staged_source` 均统一在删除切片前触发 `delete_source_graph`，保证 MySQL（`KnowledgeSource` / `KnowledgeChunk` / `Kg*`）、本地资产与 Milvus 向量四方强一致。
2. **与 Phase 3 检索与问答编排层**：
   - `HybridGraphRetriever` 保持与 `KnowledgeRetriever.retrieve(...)` 完全一致的签名与 `EvidenceBundle` 返回契约；`KnowledgeQAService` 与 `query_gate` 零侵入直接消费融合结果。
   - `knowledge_bases.py` 的 `GET /search` 保持兼容，同时支持可选参数 `include_graph: bool = False`，开启时附带图谱相关切片与 `retrieval_channels`。
3. **与前端知识库与对话视图**：
   - `GraphExplorerView.vue` 对齐 `entities` / `relations` / `stats` / `source_chunks`；
   - `DocumentListView.vue` 展示来源 `graph_status`（`building`/`ready`/`failed`）并在悬浮提示展示 `graph_error`；
   - `ChatReferencesDrawer.vue`、`botmsg.vue`、`chat/index.vue`、`streame.ts` 消费 `done.graph_triples` 与历史消息 `graph_triples`，在引用抽屉提供“原文切片出处”与“知识图谱关联三元组”双视图。

---

## 8. 异常处理与边界情况

| 异常场景 | 处理策略 |
| --- | --- |
| 知识库未开启 `graph_enabled` 或全库尚无实体/关系 | `HybridGraphRetriever` 在 `search_subgraph` 返回空时跳过图谱预算扣除，**100% 字符预算回归原文父块**，与纯 Phase 3 行为完全一致。 |
| 文档入库向量化成功，但图谱抽取 LLM 超时/限流/输出异常 | `kb_pipeline` 捕获 `stage="graph"` 异常，记录 `graph_status="failed"` 与 `graph_error`，同时推进 `source.status = "ready"`，确保 RAG 向量检索不受影响；后续可通过单文档重试或全库重建恢复。 |
| 单切片 LLM 返回非 JSON 或字段缺失 | `extract_source_graph` 在单个切片级别捕获解析异常并记录 `WARNING` 跳过该切片，继续处理其余切片，避免整篇文档图谱构建因个别脏块中断。 |
| 多个知识库联合对话（如 KB1 开启 Graph，KB2 关闭 Graph） | 仅对 `graph_enabled=True` 的 KB 执行子图查询与证据回捞；所有 KB 的实体/关系严格按 `knowledge_base_id` 隔离，绝不跨库串联。 |
| 图谱命中的切片指向正在删除或未就绪来源（`status != "ready"`） | `HybridGraphRetriever` 与 `MySQLGraphStore.search_subgraph` 强制 JOIN `KnowledgeSource` 校验 `status == "ready"`，自动剔除未就绪/已删除切片。 |
| 多跳子图膨胀（超节点/超边/长摘要） | `search_subgraph` 强制限制 `hops <= 3`、`limit`（最大节点数）、`max_relations` 与 `max_source_chunks`，并在 `meta.truncation_reasons` 中标注截断原因；`build_graph_summary` 严格不超过 `graph_budget_chars`。 |
| 历史数据库存在无 `kg_*_evidence` 记录的旧图谱数据 | `delete_source_graph` 与 `search_subgraph` 以 `kg_*_evidence` 为主，同时在撤回阶段对遗留的旧 `KgEntity.source_chunk_ids` / `KgRelation.source_chunk_id` 做防御性清理，避免升级过渡期产生脏残留。 |
| SQLite 测试环境未开启默认级联外键或表缺失 | 在 `MySQLGraphStore.delete_source_graph` 与 `delete_knowledge_base` 中显式按顺序执行 SQL `DELETE`，并检查表存在性，不赌数据库底层 `ON DELETE CASCADE`。 |

---

## 9. 测试方案及验收标准

### 9.1 自动化测试清单（全部基于内存 SQLite + Fake/Mock，零外部依赖）
1. **`tests/test_graph_store_and_migrations.py`**：
   - 验证 Alembic `upgrade head` 成功创建 `kg_entity_evidence`、`kg_relation_evidence` 及 `knowledge_source.graph_status`、`chat_message.graph_triples`；
   - 验证 `MySQLGraphStore` 实现 `GraphStore` 协议，单文档/多文档共享实体与关系的证据落库、PMI 权重更新；
   - 验证**单文档零残留撤回**：文档 A 与文档 B 共有实体 `E1` 和关系 `R1`，A 独有 `E2`、`R2`；删除文档 A 后，`E2`、`R2` 与 A 的全部证据行归零，而 `E1`、`R1` 与文档 B 的证据行完整保留。
   - 验证 `force_reparse` 重解析后旧切片与旧图谱证据无残留。
2. **`tests/test_hybrid_graph_retriever.py`**：
   - 验证纯向量未直接命中、但通过 **Graph 2-hop 子图**回捞关联切片并经过统一 Rerank 进入 `EvidenceBundle` 的跨跳召回场景；
   - 验证 **75%–80% 原文父块 + 20%–25% 图谱摘要**双轨预算分配与“图谱未用满配额自动反哺原文”机制；
   - 验证未开启图谱时自动回退 100% 原文预算，以及多 KB 联合检索时的跨库隔离性。
3. **`tests/test_graph_api_and_chat_e2e.py`**：
   - 验证 `GET /api/knowledge-bases/{kb_id}/graph` 与 `POST /api/knowledge-bases/{kb_id}/graph-search` 返回结构与字段完全一致（`entities`、`relations` 含 `source_entity_id`/`target_entity_id`/`relation_type`、`stats`、`source_chunks`）；
   - 验证文档上传启用图谱（含抽取成功与抽取失败不阻塞 `status="ready"` 两种场景）及删除文档后 `GET /graph` 零残留；
   - 验证 `/api/chat` 流式问答注入 `graph_summary` 到 LLM Prompt，并在 `done` 事件与历史消息 `GET /sessions/{id}/messages` 中返回 `graph_triples`。

### 9.2 质量门禁
- `pytest -v` 全部通过（含 Phase 0–3 既有测试零回归）；
- `ruff check .` 零错误；
- `pyrefly check` 零错误；
- 前端 `npm run type-check`（`vue-tsc --noEmit`）与 `npm run build` 验证通过。

---

## 10. 后续扩展方向

1. **Phase 5 系统级集成验收与对账脚本**：补充 MySQL 图谱节点/边/证据与 `KnowledgeChunk` 的孤立数据对账与自动修复脚本（`backend/scripts/`），并在 Docker Compose 环境下跑通端到端冒烟验证。
2. **异步图谱队列化与细粒度进度推送**：当知识库包含大量长 PDF 时，将图谱抽取拆分为按文档/按批的独立 Celery 子任务队列并向前端推送 `graph_status` 实时进度。
3. **二期图谱增强与 ReAct Tool Calling**：在 `HybridGraphRetriever` 之上，为 `agent_mode == "react"` 提供原生 `graph_search` Tool，允许推理 Agent 在多轮思考中主动发起特定实体的多跳下钻检索。
