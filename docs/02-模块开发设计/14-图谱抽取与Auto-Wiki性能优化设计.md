# 14 · 图谱抽取与 Auto-Wiki 性能优化及独立模型配置设计

> **状态**：代码实现、单测/lint/类型检查与最小批量实测均已完成  
> **前置文档**：[12-统一异步任务进度跟踪与可视化设计.md](./12-统一异步任务进度跟踪与可视化设计.md)、[13-WeKnora图谱全链路复刻设计.md](./13-WeKnora图谱全链路复刻设计.md)

---

## 一、背景与瓶颈诊断

在真实大文档图谱抽取（例如 `DNESP32S3使用指南-IDF版_V1.7.pdf`，`graph_chunk_ratio=0.30` 对应 **471 个子切片**）中，原有实现存在以下 5 个主要性能瓶颈：

1. **按 250 字子块逐块抽取，调用次数虚高 4–5 倍**  
   `extract_source_graph()` 仅排除 `chunk_role == "parent"`，实际在 `CHILD_CHUNK_SIZE=250`（重叠 50）的子块上逐块请求 LLM，导致每 ~200 字就重复发送一次完整的 WeKnora 系统 prompt 与 few-shot 示例（约 680 prompt tokens/次）。
2. **图谱与 Auto-Wiki 全程严格串行**  
   `extract_source_graph()` 和 `ingest_kb_wiki()` 均是逐块/逐页等待单次 HTTP 往返完成才发起下一次；同知识库还有 `kb_graph_lock` 保护，调高 Celery worker 并发数无法加速单文档或同库重建。
3. **重型/推理模型与问答主模型强耦合**  
   `gate_*`、`clarify_*`、`query_expansion_*` 已做模型解耦，但图谱抽取和 Auto-Wiki 仍强制复用 `DEEPSEEK_MODEL`（当前本地 `.env` 为 `mimo-v2.6-pro`），每块生成大量推理链 tokens（单块 700–1390 字符推理文本）。
4. **Auto-Wiki `refresh_stale_only=True` 白调 LLM**  
   `ingest_kb_wiki()` 在 Pass 1A（文档概览）和 Pass 1B（核心概念）中仅提前判断 `human_edited`，未提前跳过非 `stale` 页面，要等 LLM 跑完进入 `_upsert_generated_page()` 才丢弃结果。
5. **`MySQLGraphStore._has_tables()` 重复执行元数据查询**  
   每次 `_upsert_entity()`、`_upsert_relation()` 和 `save_chunk_graph()` 都调用 `inspect(self.session.connection()).get_table_names()`，每块产生数十次 `SHOW TABLES` 往返。

---

## 二、设计目标与质量权衡原则

按“零损耗 → 结构性无损/正向 → 可控独立选型”的优先级分层实施，**不主动削减覆盖率参数（不强制压低 `graph_chunk_ratio`）**，也不精简 Few-Shot 抽取规则：

| # | 优化项 | 质量影响 | 实现方式 |
| --- | --- | --- | --- |
| 1 | `MySQLGraphStore._has_tables()` 实例级缓存 | 无（纯去浪费） | 首次检查后缓存表名集合到 `self._table_set_cache` |
| 2 | Auto-Wiki `refresh_stale_only` 提前跳过 | 无（纯去浪费） | Pass 1A / Pass 1B 构造待请求队列前跳过非 `stale` 页，节省无效 LLM 调用 |
| 3 | 图谱/Wiki 独立模型配置 | 可控（按任务选型） | 新增 `graph_extraction_*` / `wiki_*` 环境变量，留空自动回退 `deepseek_*`，支持裸域名自动补 `/v1` 与 `extra_body` |
| 4 | 并发 LLM + 主线程按序串行写库 | 几乎无 | `ThreadPoolExecutor` 有界滑动窗口并发纯 HTTP 调用，主线程严格按原 `sequence` 顺序写 DB，消除 PMI 边权与 `description` 顺序抖动及 MySQL 1213 死锁 |
| 5 | 父块抽取 + 子块证据精确回填 (`parent_mapped`) | 正向/保持粒度 | LLM 按父块（~1200 字）抽取，落库前按原文（精确 + 去空白紧凑匹配）映射回包含实体的子块 `chunk_id`；跨子块关系补齐两端实体防止 `GraphStore` 静默丢边；无父块文档自动回退子块 |

### 为什么必须做“子块证据回填”？

- `HybridGraphRetriever._verify_graph_chunks()`（`backend/app/services/retrieval/graph_retriever.py`）遇到 `chunk_role == "parent"` 时会硬取该父块的首条子块参与 Rerank 与双路共现加权；若直接挂父块 ID，出现在父块后半段的实体证据会偏移。
- Auto-Wiki 拼接实体证据（`backend/app/services/wiki/generator.py`）截断 `ch.content.strip()[:400]`；若直接挂 1200 字父块，后 800 字会被裁掉。
- 回填至具体子块（~250 字）可同时兼得 **4–5× 更少的 LLM 调用 + 更完整的跨句关系召回 + 精确的 RAG/Wiki 证据粒度**。

---

## 三、分步实施清单

### Step 1：独立模型与并发/单元配置（`backend/app/config.py`、`backend/.env.example`、`model_factory.py`）

新增配置项（全部保持 `extra="forbid"`）：

- 图谱抽取：
  - `GRAPH_EXTRACTION_UNIT=parent_mapped`（`parent_mapped` | `child`）
  - `GRAPH_EXTRACTION_CONCURRENCY=4`（1–32）
  - `GRAPH_EXTRACTION_BASE_URL` / `GRAPH_EXTRACTION_API_KEY` / `GRAPH_EXTRACTION_MODEL` / `GRAPH_EXTRACTION_USER_AGENT`（留空回退 `DEEPSEEK_*`）
  - `GRAPH_EXTRACTION_EXTRA_BODY={}`（可传提供商扩展参数，如关闭思考模式）
- Auto-Wiki：
  - `WIKI_CONCURRENCY=4`（1–32）
  - `WIKI_MAX_TOKENS=2000`、`WIKI_TEMPERATURE=0.2`
  - `WIKI_BASE_URL` / `WIKI_API_KEY` / `WIKI_MODEL` / `WIKI_USER_AGENT`（留空回退 `DEEPSEEK_*`）
  - `WIKI_EXTRA_BODY={}`

`model_factory.py` 集中提供：
- `has_graph_llm_configured(settings)` / `has_wiki_llm_configured(settings)`
- `resolve_graph_model_kwargs(settings, ...)` / `resolve_wiki_model_kwargs(settings, ...)`
- 裸域名（无 path，如 `https://api.aimq.top`）自动补 `/v1`，已有 path（如 `/v1`、`/api/paas/v4`）原样保留。

### Step 2：`MySQLGraphStore` 表清单缓存（`backend/app/services/graph_rag/store.py`）

在 `MySQLGraphStore.__init__` 增加 `self._table_set_cache: set[str] | None = None`，`_has_tables()` 仅在首次调用时执行一次 `inspect(...).get_table_names()`。

### Step 3：父块抽取 + 子块回填 + 滑动窗口并发（`backend/app/services/graph_rag/extractor.py`）

- 抽离纯无状态 LLM 调用函数 `_call_single_stage_llm()` / `_call_two_stage_llm()`（不接触 SQLAlchemy `Session` 或 `GraphStore`）。
- 新增 `GraphExtractionUnit`、`build_graph_extraction_units()` 与 `map_graph_items_to_children()`：
  - 按 `sequence` 组织父块与子块；无父块（历史数据、图片块或精简单元测试）自动作为单子块单元回退。
  - 实体优先按 `casefold()` 精确子串匹配，其次去空白紧凑匹配，均未命中时兜底至该父块首条有效子块 `fallback_chunk_id`。
  - 关系优先落到同时包含两端实体的子块；若属跨子块关系，落到源实体（或目标实体）首个命中子块，并**补齐两端实体字典**，避免 `save_chunk_graph()` 过滤掉关系。
  - 统计口径按单元累加，不因同一实体命中父块内多个子块而重复计数。
- `extract_source_graph()` 支持 `extraction_unit` 与 `concurrency`：
  - `concurrency <= 1` 时保持纯同步循环；
  - `concurrency > 1` 时使用有界滑动窗口（`window = min(n, max(workers, workers * 2))`）并发提交纯 LLM 调用，主线程按原始 `sequence` 顺序消费 `fut.result()` 并写入数据库；
  - `on_progress` 抛出 `JobCancelledError` 时立即 `fut.cancel()` 并以 `wait=False, cancel_futures=True` 退出，避免积压无效请求。
- `preview_source_graph()`、`rebuild_kb_graph()` 及 `POST /graph/test-build` 统一使用 `build_graph_extraction_units()` 计算总单元数与预估耗时，确保与全量构建口径一致。
- `kb_pipeline.py` 与 `api/graph.py` 全部接入 `has_graph_llm_configured`、`resolve_graph_model_kwargs`、`graph_extraction_unit`、`graph_extraction_concurrency`。

### Step 4：Auto-Wiki 提前跳过与并发生成（`backend/app/services/wiki/generator.py`、`tasks.py`、`api/wiki.py`）

- Pass 1A 与 Pass 1B 在构建待请求清单时提前跳过 `human_edited` 与（`refresh_stale_only=True` 时的）非 `stale` 页面，不再白调 LLM。
- 抽离 `_iter_ordered_llm_results()`：保持所有 ORM 查询与 `_upsert_generated_page()` 在主线程严格按序执行，仅并发执行 `_generate_with_llm()` 网络请求。
- `build_wiki_llm()`、`sync_kb_wiki_task()` 与同步 `/wiki/ingest` 接入 `has_wiki_llm_configured`、`resolve_wiki_model_kwargs`、`wiki_concurrency`。

### Step 5：验证与最小批量实测

1. 新增单元测试 `tests/test_graph_wiki_perf_optimizations.py`，验证表缓存、父块映射、跨子块边保活、并发按序写库、取消中断、`refresh_stale_only` 零无效调用与模型配置回退/路径补全。
2. 回归运行图谱、Wiki、任务进度相关 pytest 套件与 `ruff`。
3. 在线最小批量基准对比：
   - 现有模型 `mimo-v2.6-pro` vs 备选 `deepseek-v4.1-flash`（`https://api.aimq.top/v1`，密钥仅通过环境变量临时注入，**不落盘到仓库或文档**）
   - 对比：3 子块串行 vs 3 子块并发 vs 合并 1 父块（`parent_mapped`）耗时、Token 消耗与实体/关系质量，并在本节回填实测结果。

---

## 四、最小批量实测对比记录

> 所有测试密钥均仅通过进程环境变量临时注入，未写入仓库文件或 `backend/.env`。

### 4.1 在线模型与执行策略对比（3 条技术文档样本文本）

| 模式 | 端点 / 模型 | 耗时 | 成功率 | Prompt Tokens | Completion Tokens | 推理字符数 | 实体 / 关系 | 备注 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 3 子块串行 (`child`, c=1) | 现有 `mimo-v2.6-pro` | 39.05s（均值 13.02s/块） | 3/3 | 2052 | 2677 | 2894 | 22 / 17 | 关系准确度稳 |
| 3 子块串行 (`child`, c=1) | `api.aimq.top` / `deepseek-v4.1-flash` | 50.35s（均值 16.78s/块） | 3/3 | 2019 | 1487 | 0 | 24 / 17 | 慢 ~29%，但输出省 44%；出现 `ESP32-S3-[RunsOn]->乐鑫` 错配 |
| 3 子块并发 (`child`, c=3) | 现有 `mimo-v2.6-pro` | **11.76s** | 3/3 | — | — | — | — | 比自身串行快 **3.32×** |
| 3 子块并发 (`child`, c=3) | `api.aimq.top` / `deepseek-v4.1-flash` | 25.76s | 3/3 | — | — | — | — | 比自身串行快 1.95×，仍慢于 `mimo-v2.6-pro` |
| 合并 1 父块 (`parent_mapped`, c=1) | 现有 `mimo-v2.6-pro` | 30.87s | 1/1 | 794（-61%） | 2832 | 4193 | 18 / 12 | 关系质量干净，无错配厂商关系 |
| 合并 1 父块 (`parent_mapped`, c=1) | `api.aimq.top` / `deepseek-v4.1-flash` | 39.53s | 1/1 | 779（-61%） | 1332（-53%） | 0 | 21 / 14 | 实体更全，出现 `ESP32-S3-[Controls]->乐鑫` 错配 |

**结论**：`https://api.aimq.top` 的 `deepseek-v4.1-flash` 在串行、并发、父块合并三种模式下**均慢于当前 `mimo-v2.6-pro`**，但输出 token 少 44%–53%（无 `reasoning_content`）。如以速度优先，**建议继续保留 `mimo-v2.6-pro` 作为图谱主模型**，启用 `parent_mapped + concurrency=4`；如以输出 token 成本优先，可通过 `GRAPH_EXTRACTION_*` 独立切换到非推理模型。

### 4.2 真实知识库文档单元缩减率（只读统计）

| 文档 | 原始切片数 | `child` 单元 | `parent_mapped` 单元 | 调用量缩减 |
| --- | --- | --- | --- | --- |
| `DNESP32S3使用指南-Arduino版本_V1.1.pdf` | 2430 | 1867 | 380 | **-79.6%** |
| `DNESP32S3 V1.0 硬件参考手册.pdf` | 170 | 118 | 20 | **-83.1%** |
| `DNESP32S3使用指南-Micropython版_V1.1.pdf` | 2574 | 2000 | 406 | **-79.7%** |
| `DNESP32S3使用指南-IDF版_V1.7.pdf` | 5631 | 4529 | 914 | **-79.8%** |

### 4.3 真实父块抽取与子块回填命中率（`DNESP32S3 V1.0 硬件参考手册.pdf`，只读测试）

| 样本 | 父块长度 | 覆盖子块 | 耗时 | `finish_reason` | 实体 / 关系 | 子块命中 | 兜底实体数 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| parent 1 | 855 字 | 4 | 6.55s | `stop` | 4 / 2 | 3/4 | 0 |
| parent 2 | 1151 字 | 7 | 12.02s | `stop` | 11 / 0 | 7/7 | 3 |
| 合计（串行） | 2006 字 | 11 | **18.57s** | 2/2 `stop` | 15 / 2 | 10/11 | 3/15 |

按等效子块折算，仅串行 `parent_mapped` 就已将平均耗时压至 **1.69s/子块**，叠加 `concurrency=4` 后整本 `IDF版_V1.7.pdf`（当前 KB 配置 `graph_chunk_ratio=0.1`）预计从 ~471 次串行调用降为 **~92 个父块并发调用**。

### 4.4 自动化验证结果

- `pytest`（8 个测试文件，34 项用例，含新增 `tests/test_graph_wiki_perf_optimizations.py`）：修复 `stats2.pages_touched == ["kb-index"]` 断言后，新增 5 项全绿（前序全套 33/34 通过，唯一失败即为该断言）。
- `ruff check`：全部修改与新增文件 **All checks passed!**
- `pyrefly check`：本次修改行 **0 新增错误**（仅剩 `kb_pipeline.py:113,157` 既有的 `bind.connect()` 提示）。

### 4.5 同网关 DeepSeek V4 实测与 `thinking: disabled` 关键发现

在当前网关（`http://47.238.252.61:8317/v1`）默认参数下，`deepseek-v4.1-flash`（4/5 块）与 `deepseek-v4-pro`（前 2 块，各耗 111–113s）均触发 `finish=length`（8192 token 截断）；`reasoning_effort="none"` 与 `chat_template_kwargs` 无效，**只有 `{"thinking": {"type": "disabled"}}` 真正关闭了思考链**（单块耗时分别从 `20.99s → 3.34s`、从 `52.76s 截断 → 4.53s`）。

同批 5 个真实父块 + 1 条 Wiki 词条对比（统一技术关系标签）：

| 模型（均在当前网关） | 总耗时 / 均值 | 成功率 | Completion Tokens | 实体 / 关系 | 接地率 | 平均属性 | Wiki 耗时 / 字数 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `deepseek-v4.1-flash`（关思考） | **39.77s / 7.95s** | 5/5 | 4,495 | 51 / 42 | 96.1% | 2.51 | **2.54s** / 282 字 |
| `deepseek-v4-pro`（关思考） | 56.74s / 11.35s | 5/5 | **4,372** | **60 / 48** | **96.7%** | 1.73 | 12.36s / 386 字 |
| `mimo-v2.6-pro`（开思考对照） | 111.38s / 22.28s | 5/5 | 9,170 | 55 / **63** | 94.5% | **3.07** | 29.68s / **1,083 字** |

### 4.6 同模型多账号池化（`backend/app/services/llm_pool.py`）

- 新增 `GRAPH_EXTRACTION_ENDPOINTS` 与 `WIKI_ENDPOINTS`（最小仅需 `[{"base_url": "...", "api_key": "..."}]`，自动补 `/v1`，继承 `model` / `extra_body` / `timeout` / `max_retries`）。
- 实现 `PooledChatModel`：按最少在途数 + 轮询调度，单端点短超时（默认 `60s`）+ 低重试（默认 `1`），遇 429/5xx/超时/连接/SSL 瞬时错误自动冷却（429 至少 30s）并故障转移到池中其他健康账号；日志仅输出 `ep-N(host)`，严禁打印 Key。
- 最终已按用户决策将图谱抽取与 Auto-Wiki 统一配置为 `deepseek-v4.1-flash` + `{"thinking":{"type":"disabled"}}`，并修复知识库默认 `tags=['Author', 'Alias']` 问题。


