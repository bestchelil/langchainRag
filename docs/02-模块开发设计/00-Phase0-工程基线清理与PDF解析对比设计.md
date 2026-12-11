# Phase 0 开发设计文档：工程清理、文件架构重整与基线重建

> **状态**：✅ 已完成（2026-12-09）  
> **所属阶段**：Phase 0（已纳入本机 `WeKnora-docreader-dev` 实测结论与清理重整方案）

---

## 1. 模块目标与职责

在正式开发 Phase 1–4 核心模块之前，一次性将仓库从“双代混杂 + 外围半成品堆积 + 缺失迁移测试”整理为**结构极简、边界清晰、迁移与测试基线完备**的新工程架构：
1. 下线并清理旧单库业务代码及前端 `__default_legacy__` / `ask` 入口；
2. 直接清理暂缓的外围模块及多余目录/历史一次性脚本（Git 历史保留全部记录，工作区不再保留冗杂 `archive/`）；
3. 重新整理项目目录架构（`backend/` 与 `frontend/`）；
4. 重建一套干净的初始 `migrations/`（Alembic）与 `tests/` 核心测试基线，跑通质量门禁。

---

## 2. 功能需求及边界

### 2.1 本阶段包含（In Scope）
- 清理多余目录与文件：
  - 移除根目录及 `backend/` 冗余目录：`backend/graph/`、`backend/wiki/`、`backend/pdfchain/`、`backend/output/`。
  - 移除旧单库 RAG 接口与服务：`api/documents.py`、`api/chunks.py`、`api/ask.py`、旧 `services/` 专用文件（`documents_service.py`、`processor.py`、`vector_store.py`、`purge_service.py`、`pipeline.py`、`qa_service.py`、`retrieval_service.py`、`query_gate.py`、`query_expansion.py`、`multi_query.py`、`structured_*.py`、`pdf_document_model.py`、`parse_*.py`、`table_*.py`、`pdfchain_adapter.py`、`knowledge_ingest.py`、`knowledge_chunks.py`、`knowledge_isolation.py`、`knowledge_source_import.py`、`knowledge_qa.py`）。
  - 移除暂缓/非第一阶段模块：`api/wiki.py`、`api/wiki_pages.py`、`api/connectors.py`、`api/channels.py`、`api/mcp_server.py`、`services/wiki_*.py`、`services/connectors/`、`app/agent/`、`db/wiki_models.py`、`db/connector_models.py`。
  - 清理 `backend/scripts/` 下的 30+ 个历史评估/一次性脚本，仅保留通用运维脚本（`init_db.py`、`db_check.py`、`create_user.py`、`check_model.py`）。
  - 清理前端冗余文件与旧入口：`LegacyDocumentsPanel.vue`、`LegacyChunksPanel.vue`、`views/knowledge/wiki/*`、`views/knowledge/settings/DataSourceSettings.vue`、`api/documents/`、`api/chunks/`、`api/ask/`、`api/wiki/`、`api/datasource/`、`api/integration/`、`views/chat/components/AgentStreamDisplay.vue`（视引用清理），并更新 `router/index.ts`、`stores/knowledge.ts`、`KnowledgeBaseList.vue`、`KnowledgeBase.vue`、`menu.vue`、`creatChat.vue`、`chat/index.vue`。
- 暂时保留在服务层等待 Phase 1 正式抽离的解析资产：`extractor.py`、`layout_grouping.py`、`weknora_reader.py`、`weknora_grpc.py`、`ingestion/unified_parser.py` 及 `backend/proto/docreader/`（并在 Phase 1 统一重整为 `backend/docparser/`）。
- 整理 `backend/` 核心文件布局，重建干净 `migrations/` 与 `tests/`。

### 2.2 本阶段不包含（Out of Scope）
- 不在此阶段完成 `docparser` 内部重构（Phase 1）、按 `source_id` 增量向量写入（Phase 2）、SSE RAG 问答（Phase 3）和 Graph 证据表及融合检索（Phase 4）。
- 说明：`backend/data/upload/` 为本地测试 PDF 样本且已在 `.gitignore` 中忽略，Phase 0 默认保留少量样本供 Phase 1–4 调试（`structured-assets` 垃圾缓存可一并清空）。

---

## 3. 整理后的目标文件架构

```text
langchainRag/
├── main.py                         # 应用启动入口
├── pyproject.toml                  # 依赖与 ruff / pyrefly / pytest 配置
├── alembic.ini                     # Alembic 配置
├── docker-compose.yml              # MySQL + Redis + Milvus (+ 可选 docreader)
├── docs/                           # 架构设计、模块设计、评测报告与进度看板
├── migrations/                     # 【重建】干净的初始 Alembic 迁移链
├── tests/                          # 【重建】核心单测与接口集成测试套件
├── backend/
│   ├── .env / .env.example
│   ├── proto/docreader/            # WeKnora docreader gRPC 协议定义
│   ├── db/
│   │   ├── base.py
│   │   ├── session.py
│   │   ├── models.py               # 仅 User / Tenant / AuditLog / Role / TimestampMixin
│   │   ├── knowledge_models.py     # KnowledgeBase / Member / Source / Chunk
│   │   ├── graph_models.py         # KgEntity / KgRelation (Phase 4 扩 Evidence 表)
│   │   └── chat_models.py          # ChatSession / ChatMessage
│   ├── app/
│   │   ├── config.py / errors.py / factory.py / logging_config.py
│   │   ├── middleware.py / rate_limit.py / schema.py / security.py
│   │   ├── core/                   # celery_app / health / observability / retry / shutdown / telemetry
│   │   ├── api/                    # auth.py / knowledge_bases.py / graph.py / chat.py
│   │   └── services/
│   │       ├── audit.py / chunker.py / model_factory.py / embedding_factory.py
│   │       ├── tokenizer_zh.py / reranker.py
│   │       ├── isolated_milvus.py / knowledge_embedding.py / knowledge_vector.py / kb_pipeline.py
│   │       ├── graph_rag/          # extractor.py / retriever.py
│   │       ├── ingestion/          # pipeline.py / unified_parser.py (+ 待 Phase 1 迁入 docparser)
│   │       └── (extractor.py, layout_grouping.py, weknora_reader.py, weknora_grpc.py → Phase 1 迁入 docparser)
│   └── scripts/                    # create_user.py / db_check.py / init_db.py / check_model.py
└── frontend/src/
    ├── api/                        # auth / chat / knowledge-base
    ├── components/                 # 通用组件与 ChatReferencesDrawer / Input-field / menu 等
    ├── router/ stores/ types/ utils/
    └── views/                      # auth / platform / knowledge / creatChat / chat / settings
```

---

## 4. 核心执行流程

```
[1. 清理 backend 与 frontend 冗余文件/目录]
        │
        ▼
[2. 调整 factory / celery_app / health / config / db.models / 前端路由与页面引用]
        │
        ▼
[3. 删除过时配置与死引用，检查 backend/app/api/chat.py 在无 agent 下的占位实现]
        │
        ▼
[4. 重建干净的 migrations/ (初始迁移) 与 tests/ (冒烟+鉴权+KB+迁移测试)]
        │
        ▼
[5. 跑通 pytest + ruff + pyrefly + alembic(SQLite) + frontend npm run build]
```

---

## 5. 数据结构与数据库设计

初始 Alembic 迁移包含 11 张核心表：`tenant`、`user`、`audit_log`、`knowledge_base`、`knowledge_base_member`、`knowledge_source`、`knowledge_chunk`、`kg_entity`、`kg_relation`、`chat_session`、`chat_message`（与 [03-新平台整体架构与数据模型设计.md](../01-架构设计/03-新平台整体架构与数据模型设计.md) 一致，Phase 4 再通过增量迁移演进图谱证据表）。

---

## 6. 核心模块交互与临时占位边界

- **关于 `backend/app/api/chat.py` 在 Phase 0 的处理**：
  - 由于 `app/agent/` 将在 Phase 0 清理，而 `chat.py` 当前依赖 `stream_react_agent` 与 `build_kb_tools`，Phase 0 将 `chat.py` 中 `POST /sessions/{id}/messages` 先替换为**最小化的单轮知识库关键词检索 + LLM 流式问答临时适配器**（不再依赖 `app.agent`），确保前后端均可正常编译运行；在 **Phase 3** 正式替换为完整的 `KnowledgeRetriever + KnowledgeQAService`（Vector+BM25+Rerank+澄清门控）。

---

## 7. 异常处理与边界情况

1. **环境变量 `.env` 兼容性**：`Settings` 开启 `extra="forbid"`，清理 `config.py` 中不再使用的旧字段时，需检查 `backend/.env` 中实际存在的键（仅移除代码层未用或确认 `.env` 中无冲突键，确保服务启动不因未知配置报错）。
2. **`backend/data/upload/structured-assets` 清理**：确认其属于旧结构化入库缓存，清退时仅清理缓存目录，保留测试样本 PDF 供后续 Phase 1–4 验证。

---

## 8. 测试方案及验收标准

- **迁移测试**：临时 SQLite 数据库执行 `alembic upgrade head` 成功并校验 11 张表全部存在；
- **后端门禁**：`pytest` 全量通过，`ruff check .` 零错误，`pyrefly check` 零错误；
- **路由边界验证**：测试确认 `/api/documents`、`/api/chunks`、`/api/ask`、`/api/wiki*`、`/api/connectors`、`/api/channels*`、`/api/mcp` 均返回 `404`；
- **前端构建**：`cd frontend && npm run build` 零类型与打包错误。

---

## 9. 后续扩展方向

- Phase 0 清理与基线通过后，立即进入 **Phase 1：独立 `backend/docparser/` 组件开发设计文档与实现**（整合本轮 `WeKnora-docreader-dev` 与 `extractor.extract_blocks` 评测结论）。
