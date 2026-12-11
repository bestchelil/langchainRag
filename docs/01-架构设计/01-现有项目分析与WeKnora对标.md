# 现有项目分析与 WeKnora 核心架构对标

## 一、现有项目目录结构与技术栈

### 1.1 运行环境与核心依赖

| 层级 | 组件 / 库 | 说明 |
| --- | --- | --- |
| 后端运行时 | Python 3.11+、FastAPI、Uvicorn | Web API 与 SSE 流式响应 |
| ORM 与迁移 | SQLAlchemy 2.1.1（2.0 风格）、PyMySQL、Alembic | 关系型主库（MySQL 8.0 / 测试用 SQLite） |
| 任务队列 | Celery 5.4+、Redis 7 | 异步文档解析、向量化与图谱构建 |
| 向量检索 | `pymilvus` >= 2.5.0、Milvus Standalone v2.5.4、`jieba` | Dense（COSINE）+ BM25 Function 稀疏检索 |
| 大模型与解析 | LangChain、`langchain-openai`、`pymupdf`、`pypdf`、`python-docx`、`unstructured`、`grpcio` | OpenAI 兼容协议接 DeepSeek/Embedding；本地与 gRPC 文档解析 |
| 安全与可观测 | PyJWT、`pwdlib[argon2]`、slowapi、prometheus-client | JWT 鉴权、KB RBAC、限流、指标与审计 |
| 前端 | Vue 3.5、TypeScript、Vite 7、Pinia、Vue Router、TDesign | SPA 管理台与对话界面 |

> **当前环境注意**：经实际环境检查，`.venv` 中已安装 `pymupdf`、`unstructured`、`grpc`，但尚未安装 `openpyxl`、`rapidocr_onnxruntime`、`rapid_table`；同时工作区磁盘上 `migrations/` 与 `tests/` 目录此前已被删除，需要在 Phase 0 重建干净基线。

### 1.2 现有代码双代并存现状

当前工程处于“早期单知识库 RAG 系统”向“多知识库 WeKnora 平台”演进的中间态：

1. **旧单知识库 RAG 链路**（无多库隔离概念）：
   - 模型：`TechnicalDocument`、`DocumentChunk`（`backend/db/models.py`）。
   - 接口：`/api/documents`、`/api/chunks`、`/api/ask`。
   - 链路：`documents_service.save_upload`（流式落盘 + SHA-256 去重 + 魔数嗅探）→ Celery `pipeline.ingest_document_task`（MySQL `GET_LOCK` 互斥）→ `processor.process_document_by_id`（`pdfchain` / `extractor.extract_blocks` + `layout_grouping` / `extract_text` + `chunker` 父子切分）→ `vector_store.index_document_by_id`（检查点断点续传 + 全量校验 + 置 `ready`）→ `qa_service.ask_question`（`retrieval_service.hybrid_retrieve` + `query_gate` 澄清门控 + LLM 非流式问答）。
   - 前端：`__default_legacy__` 虚拟知识库、`LegacyDocumentsPanel.vue`、`LegacyChunksPanel.vue`、`/platform/chat/ask`。

2. **新多知识库平台骨架**（已按 WeKnora 方向搭建部分模块，但存在断点与未完成扩展）：
   - 模型：`KnowledgeBase`、`KnowledgeBaseMember`、`KnowledgeSource`、`KnowledgeChunk`（`backend/db/knowledge_models.py`）、`KgEntity`、`KgRelation`（`backend/db/graph_models.py`）、`ChatSession`、`ChatMessage`（`backend/db/chat_models.py`），以及外围 `Wiki*`、`DataSourceConnector`、`SyncJob`。
   - 服务与接口：`/api/knowledge-bases`、`/api/knowledge-bases/{id}/graph*`、`/api/chat`、`/api/wiki*`、`/api/connectors`、`/api/channels/*`、`/api/mcp`。

---

## 二、现有代码链路排查发现的问题清单

通过逐文件静态走读后端路由、核心服务与前端视图，当前链路存在以下真实问题：

| 编号 | 所在位置 | 问题描述与影响 |
| --- | --- | --- |
| P1 | `backend/app/api/chat.py`、`knowledge_bases.py` | **新多知识库缺少 RAG + Graph 融合问答链路**：`/search` 只返切片、`/graph-search` 只返子图；`/api/chat` 虽然定义 `agent_mode: "react" \| "rag"`，但发消息时忽略该字段，始终强制走手写 JSON 的 `stream_react_agent`，导致稳定直答与 RAG+Graph 融合上下文缺失。 |
| P2 | `backend/app/services/ingestion/unified_parser.py` | **高价值文档识别能力未接入新链路**：新解析器 `_parse_pdf_local` 仅调用 `fitz.get_text("text")` 抽纯文本，丢弃了旧 `extractor.extract_blocks`（标题/代码启发式、页码与 `bbox`）、`pdfchain`（表格合并/续表/页眉页脚过滤）以及 `documents_service._sniff_real_type` 魔数安全校验；且 `openpyxl` 未纳入环境依赖，`.xlsx` 解析实际不可用。 |
| P3 | `backend/app/services/ingestion/pipeline.py`、`kb_pipeline.py` | **异步入库状态机过早置 `ready`**：`ingest_kb_document()` 在切分落库后直接将 `KnowledgeSource.status = "ready"`，当使用 `async_process=True` 投递 Celery 后，向量与图谱尚未生成，来源就已经显示 `ready`，存在“已就绪但检索不到”的不一致窗口。 |
| P4 | `backend/app/services/knowledge_vector.py` | **全量重嵌入 & 代数过滤缺口**：`index_knowledge_base()` 在每次单文档入库时会对整个 KB 的全部 `ready` 子块重新计算 Embedding 并 upsert，开销随文档数线性膨胀；且 `search_knowledge_base()` 在 `active_generation == 1` 时未显式带 `generation` 过滤条件。 |
| P5 | `backend/app/services/reranker.py` | **MMR 重排中文分词失效**：`_token_set()` 对 `tokenize_zh(text)` 返回的空格拼接字符串直接执行 `set(tokens)`，退化为按单字符拆集合，导致中文词级 Jaccard 多样性惩罚失真。 |
| P6 | `backend/app/services/graph_rag/retriever.py` 与 `frontend/.../GraphExplorerView.vue` | **前后端图谱总览数据结构不匹配**：后端 `GET /graph` 返回 `nodes` 与 `edges`（`source_id`/`target_id`/`relation`），而前端读取 `res.entities` 与 `res.relations`（`source_entity_id`/`target_entity_id`/`relation_type`），导致前端图谱总览无法正常显示。 |
| P7 | `backend/app/services/graph_rag/extractor.py` | **图谱单文档撤回性能与强关联短板**：`KgEntity.source_chunk_ids` 存在 JSON 字段中，删除单文档时必须加载当前 KB 全部实体并在 Python 中遍历过滤 JSON，无法通过索引 SQL 直接清理或反查。 |
| P8 | `wiki*`、`connectors/*`、`channels.py`、`mcp_server.py` | **大量外围半成品干扰核心收敛**：`connectors` 仅支持 `local_dir` 且同步后不触发向量/图谱索引；`mcp` 仅做 SQL `LIKE` 匹配；`channels` 无验签与主动回推；工程复杂度偏离当前主目标。 |

---

## 三、WeKnora 核心架构与功能思路剖析

参考腾讯开源项目 **WeKnora** 的架构模式，结合本项目 Python 技术栈，提炼出以下核心架构经验：

1. **三引擎共用统一知识底座**：
   - WeKnora 将 **RAG 快速问答**、**ReAct 推理 Agent**、**Auto-Wiki 自动维护** 统一构建在同一个多租户/多知识库底座之上。
   - 本项目第一阶段优先打通 **“统一知识底座 + RAG + Graph 融合问答引擎”**，同时在检索输出契约（`EvidenceBundle`）和会话模式路由（`rag` / 预留 `react`）上为后续 Agent 与 Wiki 留出插槽。
2. **文档解析服务化与契约解耦（`docreader` 模式）**：
   - WeKnora 把格式解析与 OCR/版面理解封装在独立的 `docreader` 组件/服务中，主后端只面向标准 `Markdown + SourceSpan + Images` 协议编程。
   - 本项目可将旧的 `extractor`、`pdfchain`、本地多格式解析以及 `weknora_grpc` 收敛进独立组件 `docparser`，通过适配器屏蔽底层引擎差异。
3. **混合检索 + 重排 + 强溯源护栏**：
   - Dense 向量 + BM25 稀疏检索双路召回 + RRF 融合 + Reranker 精排 + 父子块上下文展开，所有输出必须携带可验证的文件、页码、切片溯源。
4. **两阶段 GraphRAG 知识关联与协同**：
   - 抽取阶段：实体抽取 → 基于实体抽关系 → 共现频次（PMI）与语义强度融合定权。
   - 检索阶段：问题实体识别 → 多跳子图遍历（受控节点/边/跳数预算）→ 同时产出图谱三元组与关联原切片，与 RAG 召回联合送入上下文，弥补纯向量检索在跨段落、跨文档关系推理上的盲区。
5. **模型与存储无关的抽象边界**：
   - LLM、Embedding、Reranker、VectorStore、GraphStore 均面向接口编程，支持在知识库级别灵活配置与平滑演进。
