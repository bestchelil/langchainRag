# Phase 3 模块开发设计文档：混合检索、Rerank 与 RAG 问答闭环

> **状态**：已完成并验证  
> **所属阶段**：Phase 3  
> **涉及核心路径**：`backend/app/core/ports.py`、`backend/app/services/reranker.py`、`backend/app/services/knowledge_vector.py`、`backend/app/services/retrieval/`、`backend/app/services/qa/`、`backend/app/api/chat.py`、`backend/app/api/knowledge_bases.py`、`frontend/src/api/chat/`、`frontend/src/views/chat/`、`frontend/src/views/creatChat/`、`frontend/src/components/ChatReferencesDrawer.vue`、`frontend/src/views/knowledge/components/ChunkRetrievalView.vue`

---

## 1. 模块目标与职责

### 1.1 模块目标
在 Phase 2 多知识库隔离与增量入库流水线的基础上，打通从**跨库/单库混合检索（Dense + BM25 + RRF + Rerank + 父块按预算展开）**到**分层澄清门控（`query_gate`）与真流式 RAG 问答闭环（`KnowledgeQAService` + `/api/chat` SSE + 前端对话与溯源抽屉）**的全链路能力，并形成与 Phase 4 GraphRAG 融合检索无缝对接的 `EvidenceBundle` 标准契约。

### 1.2 核心职责
1. **补齐核心端口协议（`backend/app/core/ports.py`）**：
   - 在已有 `EmbeddingProvider`、`VectorStore` 基础上，正式补充 `RerankerProvider`、`LLMProvider` 协议与 `VectorStore.sparse_search` 声明，使检索、重排、问答编排全部面向接口编程。
2. **修复 `reranker.py` MMR 中文分词失效并封装适配器**：
   - 修复 `_token_set()` 对 `tokenize_zh()` 返回的空格拼接字符串直接做 `set(tokens)` 导致退化为单字符集合的 Bug（P5）；
   - 提供实现 `RerankerProvider` 的 `HttpCrossEncoderReranker` 与 `LocalMMRReranker`，失败时平滑降级为本地词级 MMR。
3. **构建统一检索编排层 `KnowledgeRetriever`（`backend/app/services/retrieval/`）**：
   - 支持**单知识库或跨多知识库联合检索**，对每个 KB 强制执行 `(knowledge_base_id, embedding_model_id, generation)` 三重隔离过滤与批量 SQL 权威回表校验（仅允许 `KnowledgeSource.status == "ready"` 的分块）；
   - 执行 **Dense 向量 + BM25 稀疏双路召回 → RRF 融合 → Reranker 精排 → 父块去重与字符预算贪心合并**，完整保留 `dense_score` / `dense_rank` / `sparse_score` / `sparse_rank` / `rrf_score` / `rerank_score` 明细；
   - 输出标准 `EvidenceBundle`（含 `evidence_chunks`、`context_blocks`、`citations`、`context_chars`、`budget_chars`、`retrieval_meta`，并预留 `graph_triples` / `graph_summary` 槽位供 Phase 4 接入）。
4. **构建 `KnowledgeQAService` 与分层澄清门控（`backend/app/services/qa/`）**：
   - 吸收旧系统 `query_gate.py` 分层决策（零成本确定性信号先筛 + 中间地带轻量 LLM 判定 + 强推理模型生成 grounded 澄清候选），改写为基于 `source_id` 集中度判断，任何门控异常均安全回退为直接回答；
   - 基于 `EvidenceBundle` 组装严格溯源 Prompt 与多轮会话窗口，调用 `LLMProvider.stream()` 实现**真·Token 流式生成**（替换现行 `chat.py` 同步 `invoke` 后按 32 字符假切片的过渡实现）。
5. **前后端接口对齐与交互闭环**：
   - 升级 `POST /api/chat/sessions/{id}/messages`（`agent_mode == "rag"` 走 `KnowledgeQAService` SSE 闭环；`react` 保留明确边界提示）与 `GET /api/knowledge-bases/{id}/search`（默认启用混合检索与重排）；
   - 对齐前端 `api/chat/streame.ts`、`chat/index.vue`、`botmsg.vue`、`ChatReferencesDrawer.vue`、`ChunkRetrievalView.vue`，实现 SSE `citation` / `token` / `clarification` / `error` / `done` 事件完整渲染、澄清选项一键追问、以及分数与父块出处展示。

---

## 2. 功能需求及边界

### 2.1 本阶段包含（In Scope）
- **端口抽象与适配器**：
  - `backend/app/core/ports.py` 新增 `RerankerProvider`、`LLMProvider`（支持 `generate` 与 `stream`）及可选 `sparse_search` 能力定义；
  - `backend/app/services/llm_adapter.py`（或置于 `qa/` 中）提供 `LangChainLLMProvider`（基于 `create_model` 封装真流式 `stream()` 与非流式 `generate()`）及兼容函数测试替身 `CallableLLMProvider`。
- **Reranker 修复与升级**：
  - 修复 `backend/app/services/reranker.py` `_token_set()` 的 `tokens.split()` 词级集合 Bug，规范化大小写，保留 `mmr_rerank` 与 `rerank_hits` 兼容导出；
  - 封装 `CrossEncoderReranker` / `LocalMMRReranker`。
- **混合检索与父块预算展开（`backend/app/services/retrieval/`）**：
  - 支持多知识库联合检索（按会话 `knowledge_base_ids` 逐库执行独立隔离查询后统一重排与父块预算合并）；
  - 支持每库 `KnowledgeBase.retrieval_config` 对全局 `Settings` 检索参数的轻量覆盖（如 `top_k`、`recall_k`、`rrf_k`、`budget_chars`、`rerank_enabled`、`gate_enabled`）；
  - 支持可选查询扩展（`retrieval_query_expansion_enabled`）与多路改写（`retrieval_multi_query_enabled`）开关，默认关闭、失败回退原 Query；
  - 优化 `knowledge_vector.py` `_verify_records` 的 N+1 SQL 校验为批量 `IN` 查询，并保留 `dense_score` / `dense_rank` / `sparse_score` / `sparse_rank` / `rrf_score` 供上层使用。
- **RAG 问答与澄清门控（`backend/app/services/qa/`）**：
  - 检索后先经过可选澄清门控（`retrieval_gate_enabled` 或请求/KB 开关开启时生效）；若判定 `clarify`，返回 `clarification` SSE 事件与候选追问方向，并保存可读引导文本到 `ChatMessage`；
  - 组装多轮历史（最近 N 轮 `user`/`assistant` 对话）+ `EvidenceBundle` 上下文 + 强约束引用格式提示词，流式推送 `citation` → `token...` → `done`；
  - 支持检索无命中提示（未配置向量库时的兜底或空检索安全回答）与 LLM 生成失败时的受控 `error` / 降级回复。
- **接口与前端闭环**：
  - `POST /api/chat/sessions/{session_id}/messages`、`GET /api/knowledge-bases/{kb_id}/search`；
  - 前端 `creatChat.vue` / `chat/index.vue` / `botmsg.vue` / `ChatReferencesDrawer.vue` / `ChunkRetrievalView.vue` / `api/chat/streame.ts` / `types/api.ts`。

### 2.2 本阶段边界（Out of Scope）
- **不做 GraphRAG 融合支路与图谱证据关联表**：`KgEntityEvidence` / `KgRelationEvidence` 与 `HybridGraphRetriever` 属于 Phase 4；Phase 3 仅在 `EvidenceBundle` 中保留空的 `graph_triples` 与 `graph_summary` 字段占位。
- **不实现 `agent_mode == "react"` 的多步工具调用引擎**：ReAct Agent（原生 Tool Calling）属于 Phase 5 / 二期扩展；Phase 3 在 `chat.py` 明确路由 `rag` 模式闭环，若会话选择 `react`，给出受控的提示/能力边界说明或显式错误码，不恢复脆弱的手写 JSON 循环。
- **不做数据库 Schema 迁移**：复用现有 `KnowledgeBase.retrieval_config`、`ChatSession`、`ChatMessage`（`content` / `citations` / `tool_calls`）字段，不新增数据库表或修改表结构。

---

## 3. 整体实现思路

1. **为什么先统一 `Ports` 与修复 `Reranker`，再建 `KnowledgeRetriever`？**
   - 现有 `knowledge_vector.py` 把 `rerank_hits`、`IsolatedMilvusBackend` 的耦合逻辑与单个 KB 检索混在一起，既无法跨多个 KB 联合重排，也没办法在单元测试中无缝替换 LLM/Reranker。
   - 把 `RerankerProvider` 和 `LLMProvider` 抽进 `ports.py`，先修复 `reranker.py` 中文分词在 MMR 中退化为字集合的真实 Bug（导致长中文段落多样性惩罚失真），再让 `KnowledgeRetriever` 通过协议组合 `EmbeddingProvider` + `VectorStore` + `RerankerProvider`，这样既可 100% 离线单测，又不会破坏 Phase 2 已有的 `search_knowledge_base` 测试契约。

2. **为什么多知识库检索采用“分库隔离召回 + 统一 RRF/Rerank + 按预算父块合并”？**
   - 每个 `KnowledgeBase` 拥有独立的 `embedding_model_id`、`active_generation` 与成员权限。如果直接把多个 `kb_id` 混进一次 Milvus 查询，一旦两个 KB 处于不同的 `active_generation`（例如一个 KB 刚做过 `reindex` 升到 generation=2，另一个还在 generation=1），单一 `generation == X` 过滤条件就会漏查或串库。
   - 因此必须在检索层**按 KB 逐一构造强制过滤条件** `{knowledge_base_id, embedding_model_id, generation}` 分别做 Dense + BM25 召回与 SQL 权威回表校验；之后再在应用层合并候选集并送入统一的 `RerankerProvider`（Cross-Encoder 基于语义文本相关性打分，天然跨向量空间可比；未开 Cross-Encoder 时基于归一化分数走词级 MMR），最后按排名展开父块并用字符预算 `budget_chars` 截断。

3. **为什么需要“批量 SQL 权威回表校验 + 父块去重预算展开”？**
   - 当前 `knowledge_vector.py` 对每条 Milvus 命中记录在循环内单条 `SELECT`，属于 N+1 查询；Phase 3 改为单条 `WHERE KnowledgeChunk.id.in_(...) AND KnowledgeSource.status == "ready"` 批量校验，同时验证 `knowledge_base_id`、`source_id` 和文本内容一致性，杜绝已删除或未就绪来源的幽灵向量。
   - 多个子块常来自同一个父块（如同一个章节段落）。若直接把子块或重复父块喂给 LLM，会浪费大量上下文窗口。`merge_with_budget()` 对同一 `parent_id` 只保留排名最高代表、累加记录 `hit_child_seqs`，当整段父块超出剩余 `budget_chars` 时，优先回退塞入最匹配的完整子块（标记 `truncated=True`），避免粗暴截断表格/代码块语义。

4. **为什么在 `/api/chat` 保留 `get_chat_model_fn` 兼容并升级为真流式？**
   - 现有 `chat.py` 在 `event_stream()` 里调用同步 `model.invoke()` 后再切 32 字符假推送，首字延迟（TTFT）极高；同时 Phase 0 烟雾测试依赖 `dependency_overrides[get_chat_model_fn]` 注入测试函数。
   - 通过构建 `LLMProvider`：默认实现调用 LangChain `model.stream(lc_msgs)` 真流式产出 delta chunk；当检测到测试覆盖了 `get_chat_model_fn` 时，通过适配器无缝包装成单段/流式产出，既获得生产环境低 TTFT 真流式体验，又零回归破坏已有测试。

---

## 4. 核心执行流程

### 4.1 多知识库混合检索与父块展开流程（`KnowledgeRetriever.retrieve`）

```mermaid
flowchart TD
    Q["输入: query, knowledge_base_ids, top_k, options"] --> Auth["加载并校验 KB 元数据\n(active_generation, embedding_model_id, retrieval_config)"]
    Auth --> LoopKB["遍历每个 KB"]
    LoopKB --> ExpandQ{"启用 Query 扩展 /\nMulti-Query?"}
    ExpandQ -- "否" --> SingleQ["单 Query: Dense向量 + tokenize_zh(Query) BM25"]
    ExpandQ -- "是" --> MultiQ["生成扩展词/改写查询\n(失败则安全回退单 Query)"]
    SingleQ --> Recall["Milvus 隔离检索\n强制 filter: kb_id + model_id + generation"]
    MultiQ --> Recall
    Recall --> SQLVerify["单次批量 SQL 权威回表校验\nstatus=='ready' 且 source_id/content 一致"]
    SQLVerify --> PerKBRRF["计算 RRF 分数并保留\ndense_score/rank, sparse_score/rank, rrf_score"]
    PerKBRRF --> Pool["汇聚全部 KB 已校验候选集"]
    Pool --> Rerank{"Rerank 重排\n(Cross-Encoder / 失败回退词级 MMR)"}
    Rerank --> TopChild["截取 Top-K 证据子块"]
    TopChild --> ParentExpand["按 parent_id 去重并批量回填父块\n(合并 hit_child_seqs 与 locators)"]
    ParentExpand --> Budget["merge_with_budget 贪心装入 budget_chars\n超限则优先回退完整子块"]
    Budget --> Bundle["输出 EvidenceBundle\n(evidence_chunks, context_blocks, citations, retrieval_meta)"]
```

### 4.2 RAG 流式对话与澄清门控时序（`POST /api/chat/sessions/{id}/messages`）

```mermaid
sequenceDiagram
    participant U as 前端 (chat/index.vue)
    participant API as FastAPI (/api/chat)
    participant DB as MySQL (Session/Message)
    participant RET as KnowledgeRetriever
    participant GATE as QueryGate
    participant LLM as LLMProvider

    U->>API: POST /sessions/{id}/messages {content}
    API->>DB: 校验会话归属 & 权限，读取最近历史，落库 UserMessage
    API-->>U: 200 text/event-stream

    API->>RET: retrieve(query, session.knowledge_base_ids)
    RET-->>API: EvidenceBundle (sources, context_blocks, citations)

    alt 启用澄清门控 (retrieval_gate_enabled)
        API->>GATE: evaluate_gate(evidence_chunks, query)
        alt action == "clarify"
            API->>GATE: generate_clarifications(query, evidence_chunks)
            GATE-->>API: clarifications[2..4]
            API-->>U: event: citation (逐条推送检索候选依据)
            API-->>U: event: clarification {reason, options}
            API->>DB: 保存 AssistantMessage (引导文本 + citations)
            API-->>U: event: done {status: "clarification", clarifications, citations}
        end
    end

    Note over API,LLM: 正常回答分支 (action == "answer" 或未开启门控)
    API-->>U: event: citation (逐条推送最终采纳引用)
    API->>LLM: stream(system_prompt(EvidenceBundle) + history + user_msg)
    loop 每个流式 Token
        LLM-->>API: delta
        API-->>U: event: token {delta}
    end
    API->>DB: 保存 AssistantMessage (full_answer + citations)
    API-->>U: event: done {answer, status: "generated", citations}
```

---

## 5. 数据结构与数据库设计

> **说明**：Phase 3 **不修改数据库表结构、不新增 Alembic 迁移**，完全复用现有 `knowledge_base.retrieval_config`、`chat_session`、`chat_message` 列；新增核心数据结构均为内存传递的契约对象（`dataclass` / Pydantic Schema）。

### 5.1 核心领域契约（`backend/app/services/retrieval/models.py`）

| 结构名称 | 关键字段 | 说明 |
| --- | --- | --- |
| `EvidenceChunk` | `chunk_id`, `source_id`, `knowledge_base_id`, `filename`, `sequence`, `parent_id`, `parent_sequence`, `content`, `page`, `block_type`, `locators`, `dense_score`, `dense_rank`, `sparse_score`, `sparse_rank`, `rrf_score`, `rerank_score`, `score`, `rank` | 检索与重排后的子块级证据，完整携带双路排名与来源坐标 |
| `ContextBlock` | `block_id`, `parent_id`, `source_id`, `knowledge_base_id`, `filename`, `sequence`, `content`, `truncated`, `hit_child_ids`, `hit_child_seqs`, `page`, `block_type`, `locators`, `score` | 按父块去重并经 `budget_chars` 裁剪后的上下文块，直接喂给 Prompt |
| `CitationItem` | `index`, `chunk_id`, `source_id`, `knowledge_base_id`, `filename`, `page`, `sequence`, `content`, `parent_content`, `score`, `dense_score`, `sparse_score`, `rrf_score`, `rerank_score`, `locators` | 推送给 SSE `citation` 事件及落库 `ChatMessage.citations` 的标准引用项 |
| `EvidenceBundle` | `query`, `knowledge_base_ids`, `evidence_chunks`, `context_blocks`, `citations`, `context_chars`, `budget_chars`, `retrieval_meta`, `graph_triples` *(默认空列表)*, `graph_summary` *(默认空串)* | 检索层输出唯一标准产物；`graph_*` 字段为 Phase 4 GraphRAG 预留零破坏接入位 |

### 5.2 `KnowledgeBase.retrieval_config` 支持的可选配置项（JSON）

```json
{
  "top_k": 5,
  "recall_k": 20,
  "rrf_k": 60,
  "budget_chars": 4000,
  "rerank_enabled": true,
  "gate_enabled": false,
  "query_expansion_enabled": false,
  "multi_query_enabled": false
}
```
> 向后兼容约定：`KnowledgeBase.retrieval_config` 现有键（如 Phase 4 已使用的 `graph_enabled`、`entity_types`、`graph_hops`）保持原样保留与透传，更新时采用局部字段校验与合并，不得覆盖已有 Graph 配置。

### 5.3 SSE 事件协议扩展（`/api/chat/sessions/{id}/messages`）

| SSE `event` 名 | `data` JSON 结构 | 消费端行为 |
| --- | --- | --- |
| `citation` | `CitationItem` 字典（含 `chunk_id`, `source_id`, `knowledge_base_id`, `filename`, `page`, `content`, `score`, `rrf_score`, `rerank_score`, `locators`） | 实时追加当前助手消息的 `citations` 与右侧抽屉列表 |
| `token` | `{"delta": "..."}` | 增量追加到助手 Markdown 正文 |
| `clarification` | `{"reason": "...", "options": ["...", "..."]}` | 在 `botmsg.vue` 渲染可点击澄清按钮组 |
| `error` | `{"code": "GENERATION_FAILED" \| "UNSUPPORTED_MODE" \| ..., "message": "..."}` | 前端展示明确错误提示并停止加载态 |
| `done` | `{"answer": "...", "status": "generated" \| "clarification" \| "retrieval_only", "thinking_trace": "", "tool_calls": [], "citations": [...], "clarifications": [...], "retrieval_meta": {...}}` | 同步终态正文、引用、澄清列表与元信息 |

---

## 6. 核心类、函数及接口设计

### 6.1 端口协议扩展（`backend/app/core/ports.py`）

```python
class VectorStore(Protocol):
    def ensure_collection(self) -> None: ...
    def upsert(self, *, records: Sequence[dict]) -> None: ...
    def search(
        self, *, vector: Sequence[float], top_k: int, filters: Mapping[str, str | int]
    ) -> Sequence[dict]: ...
    def sparse_search(
        self, *, query_tokens: str, top_k: int, filters: Mapping[str, str | int]
    ) -> Sequence[dict]: ...
    def delete_source_vectors(self, *, knowledge_base_id: str, source_id: str) -> None: ...
    def delete_stale_generations(self, *, knowledge_base_id: str, keep_generation: int) -> None: ...


class RerankerProvider(Protocol):
    """Protocol for cross-encoder or local diversity rerankers."""

    def rerank(
        self,
        *,
        query: str,
        hits: Sequence[Mapping[str, Any]],
        top_k: int,
    ) -> list[dict[str, Any]]: ...


class LLMProvider(Protocol):
    """Protocol for text generation and token-by-token streaming."""

    def generate(self, messages: Sequence[Mapping[str, str]]) -> str: ...

    def stream(self, messages: Sequence[Mapping[str, str]]) -> Iterator[str]: ...
```
> **向后兼容设计**：针对部分只实现 `search` 未实现 `sparse_search` 的测试 Fake Backend，在运行时通过 `getattr(backend, "sparse_search", None)` 安全探测，若缺失则自动退化为单路 Dense 检索，确保 Phase 2 单测 100% 兼容。

### 6.2 Reranker 服务修复与适配器（`backend/app/services/reranker.py`）

- 修复 `_token_set(text: str) -> set[str]`：
  ```python
  def _token_set(text: str) -> set[str]:
      tokens = [tok.lower() for tok in tokenize_zh(text).split() if tok.strip()]
      if tokens:
          return set(tokens)
      return {ch for ch in text.lower() if not ch.isspace()}
  ```
- 提供 `LocalMMRReranker`（封装 `mmr_rerank`）与 `HttpCrossEncoderReranker`（调用外部 `/rerank` 接口并在异常或空返回时自动降级到 `LocalMMRReranker`），以及工厂函数 `build_reranker(settings: Settings) -> RerankerProvider`。

### 6.3 检索编排模块（`backend/app/services/retrieval/`）

- `models.py`：定义 `EvidenceChunk`、`ContextBlock`、`CitationItem`、`EvidenceBundle`、`RetrievalOptions`。
- `budget.py`：
  - `expand_parents(session, evidence_chunks)`：按 `parent_id` 去重（无 `parent_id` 时使用自身），批量 SQL 查询父块及 `KnowledgeSource.filename`，保留命中排名序并聚合 `hit_child_ids` / `hit_child_seqs`；
  - `merge_with_budget(parents, *, budget_chars, evidence_by_id)`：贪心装入 `budget_chars`；当父块超预算时，在 `matching_children` 中按排名寻找可完整放入的命中子块并标记 `truncated=True`，否则按可用空间裁剪并终止，保证实际输出字符数严格 `<= budget_chars`。
- `retriever.py`：`KnowledgeRetriever` 类：
  - `__init__(self, *, session, embeddings, vector_store, reranker, settings)`
  - `retrieve(self, *, query: str, knowledge_base_ids: Sequence[str], options: RetrievalOptions | None = None) -> EvidenceBundle`
  - 核心步骤：
    1. 加载目标 KBs 并检查各自 `embedding_model_id` 与当前配置的兼容性；
    2. 按 KB 分别执行 Dense + BM25（`mode="hybrid"|"dense"|"sparse"`）召回，**单次批量 SQL 回表校验**（`KnowledgeChunk` join `KnowledgeSource` where `status == "ready"` and `kb_id == current_kb_id` + 校验 `source_id` 与 `content` 一致）；
    3. 每个 KB 内做 RRF（保留 `dense_score`/`dense_rank`/`sparse_score`/`sparse_rank`/`rrf_score`），汇聚全库候选；
    4. 调用 `reranker.rerank(query=..., hits=..., top_k=top_k)` 生成 `EvidenceChunk` 列表；
    5. 调用 `expand_parents` + `merge_with_budget` 生成 `ContextBlock` 列表与 `CitationItem` 列表，返回 `EvidenceBundle`。
- 保留 `backend/app/services/knowledge_vector.py` 中的 `search_knowledge_base(...)` 供已有调用方及测试兼容，内部复用批量校验与 RRF 分数保留逻辑。

### 6.4 问答与门控模块（`backend/app/services/qa/`）

- `query_gate.py`：
  - `GateDecision(action, confident, reason, source, options)`；
  - `evaluate_gate(evidence_chunks, *, query_text, settings, llm_provider=None) -> GateDecision`：
    1. 空命中处理：无命中块时交由上层策略决定直接提示“未找到相关文档”或触发澄清（注意：针对“知识库为空/未配置检索后端”场景，不强行编造澄清选项）；
    2. `dual_consensus`：Top-1 证据块在 `dense_rank == 1 and sparse_rank == 1` → 直接回答；
    3. `dispersion`：统计 Top-K 证据块的 `source_id` 集中度，低于 `gate_doc_concentration_threshold` → 触发澄清；
    4. 中间地带调用轻量 Gate 模型判定（配置 `gate_*` 或回退 `deepseek_*`），任何异常/解析失败一律安全回退 `action="answer"`。
  - `generate_clarifications(query_text, evidence_chunks, *, settings, llm_provider=None) -> list[str]`：生成 2–4 个带关键术语的中文候选方向，失败返回 `[]` 并退化为直接回答。
- `qa_service.py`：
  - `build_rag_messages(query: str, bundle: EvidenceBundle, *, history: Sequence[Mapping[str, str]], assistant_role: str) -> list[dict[str, str]]`：组装包含严格引用指令与编号上下文块的对话消息；
  - `KnowledgeQAService`：
    - `stream_answer(self, *, query: str, knowledge_base_ids: Sequence[str], history: Sequence[Mapping[str, str]], options: RetrievalOptions | None = None) -> Iterator[dict[str, Any]]`：产出统一事件字典序列（`citation` / `clarification` / `token` / `error` / `done`），支持多轮、无命中保护与 LLM 异常降级；
    - `LangChainLLMProvider` & `CallableLLMProvider`（兼容旧 `get_chat_model_fn` 依赖注入）。

### 6.5 API 接口升级

1. **`GET /api/knowledge-bases/{kb_id}/search`**（`backend/app/api/knowledge_bases.py`）：
   - 新增可选查询参数 `mode: Literal["hybrid", "dense", "sparse"] = "hybrid"`；
   - 默认即传入 `settings` 启用混合检索（BM25 + Dense + RRF + Rerank），不再仅在 `expand_parents=true` 时才开启混合检索；
   - 返回条目增加 `dense_score`、`sparse_score`、`rrf_score`、`rerank_score`、`page`、`locators`，并在 `expand_parents=true` 时附带 `parent_content` 与 `parent_id`。
2. **`POST /api/chat/sessions/{session_id}/messages`**（`backend/app/api/chat.py`）：
   - 校验用户与会话归属，并再次确认 `session.knowledge_base_ids` 当前权限（防止后续被移出 KB 成员后仍可读取）；
   - 按 `agent_mode` 分支：
     - `agent_mode == "rag"`：通过 `KnowledgeQAService.stream_answer(...)` 真流式输出 SSE 事件，并在流结束后可靠持久化 `ChatMessage(role="assistant", ...)`；
     - `agent_mode == "react"`：在 Phase 3 显式返回受控 SSE `error` / `done` 提示“ReAct Agent 模式将在后续阶段接入，请切换为 RAG 模式”，防止静默错走旧基线。
   - 新增可覆写依赖 `get_qa_service`（内部保留对 `get_chat_model_fn` 覆盖的自动适配），便于集成测试不依赖外部 LLM/Milvus 运行。

---

## 7. 与其他模块的交互方式

1. **与 Phase 2 入库流水线**：
   - 检索唯一准入条件为 `KnowledgeSource.status == "ready"` 与 `kb.active_generation`；未完成解析、向量化中（`indexing`）、失败（`failed`）或删除中（`deleting`）的文档不会进入检索结果。
   - 入库时写入的 `locators[0].context_header`、`page`、`block_type`、`parent_id` 在 Phase 3 检索展开与前端引用抽屉中被完整消费。
2. **与 Phase 4 GraphRAG 的预留接口**：
   - `EvidenceBundle` 中已预留 `graph_triples` 与 `graph_summary` 字段；`build_rag_messages` 预留图谱摘要段渲染钩子。Phase 4 只需让 `HybridGraphRetriever` 填充同一 `EvidenceBundle`，`KnowledgeQAService` 与 `/api/chat` 无需改协议即可升级为 RAG + Graph 融合问答。
3. **与前端视图**：
   - `frontend/src/api/chat/streame.ts` & `types/api.ts`：新增 `onClarification`、`onError` 回调解析，`ChatCitation` 补齐分数字段与 `parent_content`；
   - `frontend/src/views/chat/index.vue` & `botmsg.vue`：支持实时流式展示、`clarification` 候选方向按钮点击直接作为下一轮追问发送、以及将 `error` 事件明确渲染而非静默空回复；
   - `frontend/src/components/ChatReferencesDrawer.vue`：展示每条引用的来源文件名、页码、RRF/Rerank/Dense/BM25 分数明细，支持折叠展开所属父块正文；
   - `frontend/src/views/knowledge/components/ChunkRetrievalView.vue`：支持选择检索模式（`hybrid` / `dense` / `sparse`）并可视化双路得分明细与父块展开。

---

## 8. 异常处理与边界情况

| 异常场景 | 处理策略 |
| --- | --- |
| 会话未绑定知识库（`knowledge_base_ids=[]`） | 跳过检索，直接给出明确引导或基于通用指令安全提示“当前会话未关联知识库，请先选择知识库”；禁止触发外部 Embedding 调用 |
| 未配置 Embedding / IsolatedMilvus（如单测或极简环境） | `/api/knowledge-bases/{kb_id}/search` 明确返回 `503`；`/api/chat` 在 `rag` 模式下记录日志并安全降级为 SQL 字面子块检索或空证据兜底，不让新建会话接口 500 崩溃 |
| KB `embedding_model_id` 与系统当前 `settings.embedding_model` 不一致 | 校验不通过时跳过或记录隔离告警（绝不拿 B 模型的 Query 向量去搜 A 模型的索引），在 `retrieval_meta.warnings` 中返回明确原因 |
| 外部 Cross-Encoder `/rerank` 接口超时、报错或返回异常索引 | 记录 `WARNING` 日志并自动降级为修复后的本地词级 `LocalMMRReranker`，保证检索不中断 |
| 单个 KB 存在已删除或刚重解析的幽灵 Milvus 记录 | 批量 SQL 回表校验自动剔除不满足 `status == "ready"` 或 `content` 不匹配的条目，避免污染最终 Top-K |
| 启用 `query_gate` 时 Gate/Clarify 模型不可用或返回非 JSON | 捕获异常并安全降级为 `action="answer"`（或空澄清列表退化为直接回答），绝不阻断问答主链路 |
| 流式生成中途 LLM 报错或客户端主动 `Abort` | 客户端断开时及时停止模型迭代且不写入残缺脏数据或按需记录中断；LLM 抛出异常时推送 `event: error` 并降级保存一条标注“生成失败/仅返回检索出处”的回复或提示，保持会话状态一致 |
| 会话绑定了后来被撤销成员权限的知识库 | 每次发消息前重新执行 `_authorize_kbs` 校验，越权立即返回 `403` |

---

## 9. 测试方案及验收标准

### 9.1 自动化测试清单（全部基于内存 SQLite + Fake/Mock，无外部网络依赖）
1. **`tests/test_reranker_and_ports.py`**：
   - 验证 `RerankerProvider` / `LLMProvider` 协议契约；
   - 验证 **MMR 中文分词修复**：构造中文同义词重叠文档，确认 `_token_set` 按词切分而非按单字切分，重复内容的 Jaccard 惩罚显著高于不同主题文档；
   - 验证 `HttpCrossEncoderReranker` 正常重排及 HTTP 报错时自动回退 `LocalMMRReranker`。
2. **`tests/test_hybrid_retriever.py`**：
   - 验证**多知识库联合检索 + 各自 `generation` 隔离**：KB1(`gen=2`) 与 KB2(`gen=1`) 联合查询各自只命中对应代数与模型向量；
   - 验证**批量 SQL 校验**：过滤 `status != "ready"` 或内容篡改的幽灵记录；
   - 验证 **Dense + BM25 + RRF 分数保留**与**父块去重预算展开**（同父块多子块仅展开 1 个父块，超预算时回退完整命中子块而非粗暴腰斩）；
   - 验证 `EvidenceBundle` 结构及 `graph_triples`/`graph_summary` 占位字段。
3. **`tests/test_qa_service_and_gate.py`**：
   - 验证 `query_gate`：`dual_consensus` 直接答、`source_id` 分散触发 `clarify`、LLM 异常安全降级 `answer`；
   - 验证 `KnowledgeQAService.stream_answer` 真流式事件顺序（`citation` → `token...` → `done`）、澄清分支、空检索分支、LLM 失败降级分支；
   - 验证历史消息窗口裁剪与 Prompt 引用约束。
4. **`tests/test_chat_and_search_api.py`**：
   - 端到端 FastAPI TestClient 测试：上传/准备双 KB 文档 → 创建 `rag` 会话 → 调用 `POST /api/chat/sessions/{id}/messages` 验证 SSE `citation` / `token` / `done` 事件与 `ChatMessage.citations` 持久化；
   - 验证 `clarification` 模式 SSE 输出与二次追问；
   - 验证 `GET /api/knowledge-bases/{kb_id}/search?mode=hybrid|dense|sparse&expand_parents=true` 权限拦截与返回值；
   - 验证越权跨租户/被移除成员在会话发消息时返回 `403`。

### 9.2 质量门禁
- `pytest -v` 全部通过（含 Phase 0–2 全部现有测试无回归）；
- `ruff check .` 零错误；
- `pyrefly check` 零错误；
- `frontend`: `npm run build` 构建成功且类型检查通过。

---

## 10. 后续扩展方向

1. **Phase 4 GraphRAG 融合接入**：在 `EvidenceBundle` 的 `graph_triples` 与 `graph_summary` 槽位中注入 k-hop 子图证据，实现 75% 原文父块 + 25% 图谱三元组摘要的双轨上下文预算分配。
2. **上下文窗口 Token 精确预算与多语言分词增强**：将字符近似预算升级为基于 `tiktoken` / 模型分词器的 Token 精确预算，支持为代码/技术缩写配置自定义 `jieba` 词典。
3. **Phase 5 / 二期 `react` 模式与检索配置 UI**：实现基于原生 Tool Calling 的 `ReActAgentRunner` 替换 `react` 占位分支，并在知识库设置弹窗中开放 `retrieval_config` 可视化调参面板。
