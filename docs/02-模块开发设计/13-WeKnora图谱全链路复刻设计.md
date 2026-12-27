# 13 - WeKnora 图谱全链路复刻设计（双后端 + 单阶段抽取 + 交互式力导向画布）

> 状态：代码、单测、类型检查与前端构建已通过（待在途 `IDF` 文档图谱任务结束后执行迁移 `e9f1b2c3d406` 并重启 `api` / `worker`）  
> 日期：2026-12-21  
> 约束：保留 `chunk_ratio` / `_sample_chunks_evenly` 默认均匀抽样（默认 `30%`）用于测试成本控制。

---

## 一、背景与根因

1. 原图谱总览 `MySQLGraphStore.get_overview` 未做 `ORDER BY`，直接 `LIMIT 80` 返回任意顺序实体，且仅拉取两端都在该集合内的边；前端 `GraphExplorerView.vue` 又硬截断 `rawNodes.slice(0, 48)` 并画成静态双同心圆 SVG，导致即使库内有 `1,036` 实体 / `1,526` 关系，画面仍显得稀疏且混入 `\n`、`%d` 等噪声实体。
2. 原抽取链路采用两阶段简化 Prompt（`max_tokens=2000`），缺少 WeKnora 生产单阶段 `extract_graph`（节点属性 + 关系标签 `tags` + Few-shot 示例 + `custom_instructions`）、`ErrModelDeclined` 拒答跳过、`ExtractConfig` 配置向导与对话侧图谱工具结果卡片。
3. 问答侧 `chat.py` 装配 `HybridGraphRetriever` 时未传入 `entity_llm`，查询实体仅走正则与 jieba 分词。

---

## 二、总体架构（双后端可切换）

| 层级 | 默认（MySQL，零额外内存） | 可选（`NEO4J_ENABLE=true`） |
| --- | --- | --- |
| 存储实现 | `MySQLGraphStore`（邻接表 + `kg_entity_evidence` / `kg_relation_evidence`） | `Neo4jGraphStore`（`neo4j:2025.10.1` + `APOC`，`docker-compose` `profiles: ["neo4j", "full"]`） |
| 工厂入口 | `get_graph_store(session, settings)`（`backend/app/services/graph_rag/factory.py`） | 同左，延迟导入 `neo4j` 驱动（`pip install 'neo4j>=5.28.0'`） |
| 命名空间与撤回 | `(knowledge_base_id, source_id)` 联合索引精确撤回 | `ENTITY<kb_id>` 标签 + `chunks`/`source_ids` 并集与精确撤回；`clear_kb_graph` 走 `apoc.periodic.iterate` |
| 查询排序 | 对齐 WeKnora `graphSearchCypher`：优先有关系节点、精确匹配→短名→字母序；总览默认按全库度数降序 | 同左（Cypher 原生实现） |

新增数据库迁移 `migrations/versions/e9f1b2c3d406_ext5_kg_entity_attributes.py`（基于 `d8e4a1f2c905`）：为 `kg_entity` 增加可空 JSON 列 `attributes`，增量合并 WeKnora 抽取的实体属性列表。

---

## 三、WeKnora 抽取链路与向导 API

- **单阶段默认抽取**（`backend/app/services/graph_rag/extractor.py`）：
  - `ExtractConfig`（`extraction_mode`、`tags`、`text`、`nodes`、`relations`、`custom_instructions`），兼容旧 `entity_types` / `graph_hops` / `graph_chunk_ratio`。
  - `build_weknora_graph_messages()` 复刻 WeKnora `QAPromptGenerator.Render`（`# Examples` / `Q:` / `A: ```json` / `# Question`）。
  - `parse_weknora_graph_json()` 解析混合 `{entity, entity_attributes}` / `{entity1, entity2, relation}` 数组、合并重复实体属性、过滤自环与噪声实体（`\n`、`\r`、`\t`、`%d` 等）。
  - `ModelDeclinedError` 复刻 WeKnora `ErrModelDeclined`：自然语言拒答且正常结束时跳过，不计入失败或重试；长度截断（`finish_reason="length"`）保持可重试。
  - `select_graph_chunks()` 跳过纯图片占位块与空块，随后**保留 `_sample_chunks_evenly` 均匀抽样**。
  - 默认 `graph_extraction_mode="single_stage"`、`graph_extraction_max_tokens=8192`、`graph_extraction_temperature=0.3`；两阶段函数完整保留并支持通过 `extraction_mode="two_stage"` 切换。
- **查询实体提取**：`chat.py` 装配 `HybridGraphRetriever` 时默认接入 `entity_llm`（`GRAPH_QUERY_ENTITY_LLM_ENABLED=true`，失败自动回退正则/jieba）。
- **新增 API（`backend/app/api/graph.py`）**：
  - `GET /graph`：支持 `limit`（默认 120，最大 300）、`max_relations`（默认 400）、`include_isolated`、`sort_by=degree|chunks|name`、`source_id`。
  - `GET /graph/ego`：以单实体为中心展开 `k-hop` Ego 子图（供双击聚焦与 Bloom 展开）。
  - `GET /graph/entities/{entity_id}`：返回实体属性、入边/出边及已校验 `ready` 原文证据切片。
  - `POST /graph/extract/fabri-tag`：随机推荐关系标签。
  - `POST /graph/extract/fabri-text`：按标签生成 50–200 字示例文本。
  - `POST /graph/extract/text-relation`：按标签试提取示例文本节点与关系（过滤未知标签）。

---

## 四、前端交互复刻

1. **纯 TS + SVG 布局引擎**（`frontend/src/views/knowledge/components/graphLayout.ts`）：移植 WeKnora `wikiGraphLayout.ts`，含 `sqrt(degree)` 节点半径、确定性多层 Louvain 社区发现、连通分量独立打包、二维网格斥力 + 度数归一化弹簧 + 碰撞检测、孤立/切片外节点 shelf、屏幕空间标签避让、平滑样条社区轮廓。
2. **知识图谱画布**（`frontend/src/views/knowledge/components/GraphExplorerView.vue`）：
   - 拖拽节点固定、背景平移、滚轮缩放、适应画布、`flyTo` 动画、社区聚焦列表与轮廓、实体类型图例、层级细节滑块（0–3）、文档筛选、孤立点/箭头/社区轮廓开关。
   - 交互：单击打开右侧详情 `t-drawer`（属性、出/入边跳转、原文证据切片）；双击切换 Ego 中心；`Shift+单击` 或悬停 `⊕` 按钮进行 Bloom 增量展开（保持既有坐标不跳动）。
   - 保留 `activeGraphJob` 实时进度条、测试构建预览弹窗与重建确认流程。
3. **ExtractConfig 配置向导抽屉**（`frontend/src/views/knowledge/components/GraphConfigDrawer.vue`）：复刻 WeKnora `GraphSettings.vue`，支持切换后端/模式、`tags` 生成、`custom_instructions`、生成示例文本与试提取预览、增删示例节点/关系。
4. **对话侧图谱结果卡片**（`frontend/src/views/chat/components/GraphQueryResultsCard.vue`）：接入 `AgentStreamDisplay.vue`，展示 `kb_graph_explore` 的配置摘要、命中实体/三元组及可折叠原文证据卡片。
5. **TDesign 按需注册**：`frontend/vite.config.ts` 补充注册 `Drawer` 与 `Slider`。

---

## 五、配置开关

```env
NEO4J_ENABLE=false
NEO4J_URI=bolt://localhost:7687
NEO4J_USERNAME=neo4j
NEO4J_PASSWORD=password
GRAPH_EXTRACTION_MODE=single_stage
GRAPH_EXTRACTION_MAX_TOKENS=8192
GRAPH_EXTRACTION_TEMPERATURE=0.3
GRAPH_QUERY_ENTITY_LLM_ENABLED=true
```

启用 Neo4j + APOC：
1. 安装驱动：`pip install 'neo4j>=5.28.0'`（或 `uv sync --extra neo4j`）。
2. 启动可选容器：`docker compose --profile neo4j up -d neo4j`。
3. 设置 `NEO4J_ENABLE=true` 并重启 `api` / `worker`。

---

## 六、验证与上线步骤

- 已通过：
  - `pytest`（含新增 `tests/test_weknora_graph_replication.py`）：26 passed
  - `ruff check`（全部本次改动/新增文件）：0 errors
  - `pyrefly check`（全部本次改动/新增文件）：0 errors
  - 前端 `npm run build`（`vue-tsc -b && vite build`）：通过
- 待在途图谱任务（`DNESP32S3使用指南-IDF版_V1.7.pdf`，`kb_job=6f3bbbd2-...`）结束后执行：
  1. `docker compose exec -T api alembic upgrade head`（升至 `e9f1b2c3d406`）
  2. `docker compose restart api worker`
  3. 刷新前端页面（若 `t-drawer`/`t-slider` 未生效请重启 `5173` 端口上的 Vite 服务）
