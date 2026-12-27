# 15 · Auto-Wiki 与图谱断点续传及质量修复设计

> **状态**：代码修复、34 项单测/`ruff` 及在线中断续跑与 29 页全量重跑实测均已通过    
> **前置文档**：[08-二期-AutoWiki知识维基引擎设计.md](./08-二期-AutoWiki知识维基引擎设计.md)、[12-统一异步任务进度跟踪与可视化设计.md](./12-统一异步任务进度跟踪与可视化设计.md)、[14-图谱抽取与Auto-Wiki性能优化设计.md](./14-图谱抽取与Auto-Wiki性能优化设计.md)

---

## 一、背景与实测问题汇总（2026-12-22）

基于知识库 `技术文档`（4 份 ESP32-S3 PDF，`graph_chunk_ratio=0.15`，`parent_mapped` 226 个父块单元，最终产出 **2,081 实体 / 2,267 关系 / 5,009 证据** 及 **29 页 Auto-Wiki**）进行了全链路与取消/续跑实测，共确认 **12 项问题**：

### P0 · 阻断与数据可靠性

| # | 问题 | 根因定位 | 实测现象 |
| --- | --- | --- | --- |
| 1 | **MySQL `wiki_kb_lock()` 锁永久泄漏** | `backend/app/services/wiki/generator.py` 在 ORM `session` 上执行 `GET_LOCK` / `RELEASE_LOCK` | 取消 Auto-Wiki 任务后 `session.rollback()` 归还连接，后续 `RELEASE_LOCK` 落在另一连接上；连接 `2527` 长期 `Sleep` 占锁（`IS_FREE_LOCK=0`），后续任务全返回 `busy` 被跳过 |
| 2 | **图谱重建与 Auto-Wiki 缺少断点续传** | `rebuild_kb_graph()` 启动即 `clear_kb_graph()` 且未重置其他文档 `graph_status`；`ingest_kb_wiki()` 仅在末尾单次 `session.commit()` | Wiki 在 `4/29` 取消后 **5 个已生成页面全部回滚**（DB 为 0 页）；图谱重建取消后，其余 3 篇旧数据已被清空却仍误标 `graph_status=ready` |
| 3 | **取消延迟高（40–60s）且后台线程继续重试** | 并发窗口按序阻塞在 `fut.result()` 上；`rebuild_kb_graph()` 文档切换边界未检查取消标志 | Wiki 取消滞后 53s，图谱取消滞后 40–60s；任务返回 `cancelled` 后仍有在途 HTTP 请求重试并收到 `200 OK` |

### P1 · 可用性与内容质量

| # | 问题 | 根因定位 | 实测现象 |
| --- | --- | --- | --- |
| 4 | **LLM JSON 截断导致整页存为原始 JSON** | `wiki_max_tokens=2000` 截断；`_parse_llm_page_output()` 降级失败直接返回原始文本 | `cmd` 页（3,852 字符）正文为未闭合 ` ```json { ... `，`summary` 变成 ```` ```json ````，且 `linkify` 把双链注入了 JSON 字符串 |
| 5 | **`linkify_content()` 正则替换破坏正文** | 无 ASCII 词边界、不跳过标题与未闭合代码围栏、无嵌套防护、不保留原文展示名 | 出现 12 处词内截断（`O[[led]]`、`[[led]]C`、`[[spi]]L`、`[[iic]]_`、`N[[esp32-s3]]`、`RGB[[spilcd]]`）、8 处标题注入（`spilcd` 标题变为 `# [[lcd]]`）、丢失原名（`[[广州市星翼电子科技有限公司]]DNESP32S3`）及旧数据嵌套 `[[[[...]]]]` |
| 6 | **文档概览页仅抽到封面/目录/联系方式** | `generator.py` 取 `curated_src_chunks[:6]`（顺序前 6 块） | 4 篇 PDF 概览页只含版本修订、淘宝/B站链接及目录前两行 |
| 7 | **全部实体 `entity_type="Concept"` 导致目录扁平** | `single_stage` 模式不输出实体类型 | 24 篇实体页全部堆进 `核心概念/Concept` 单一目录 |
| 8 | **Top 24 混入单字母/代码变量噪音与同名冲突** | 仅按度+证据数排序，无噪音过滤与跨页冲突别名防护 | 选中 `t`（合并了 `uint8_t t` 与 SPI 变量）、`cmd`、`esp_error_check`、`vtaskdelay`、`setup`、`app_main`、`主机`；`lcd` 与 `spilcd` 互为别名 |

### P2 · 可观测性与工程效率

| # | 问题 | 根因定位 | 实测现象 |
| --- | --- | --- | --- |
| 9 | **Lint 健康检查盲区** | `lint.py` 不检查嵌套双链/未闭合围栏/原始 JSON；`kb-index` 掩盖孤儿页 | 存在严重排版与 JSON 截断，Lint 仍报全绿（0 断链 / 0 孤儿） |
| 10 | **多端点池单点超时拖慢吞吐** | 默认 `max_retries=1` + `timeout=60s` 叠乘 | 挂死端点单次拖住线程 ~125s 才冷却故障转移（实测 `ep-2` 超时 7 次） |
| 11 | **统计与 ETA 指标失真** | `rebuild_kb_links()` 正文与链接各计 1 次；`reporter.start()` 在等锁前启动计时 | 29 页报 `linked_pages=56`；等锁 137s 被计入 `elapsed_sec` 导致 ETA 虚高约一倍 |
| 12 | **Celery Worker 热改未重载（运维提醒）** | 挂载卷运行 `--pool=threads` 不自动重载 | 测试初期运行 4 小时前旧代码（259 vs 226 单元），需在变更后重启 Worker |

---

## 二、分步修复方案与优先级

### Phase A · P0 并发锁、断点续传与取消响应

1. **修复 `wiki_kb_lock()`（`backend/app/services/wiki/generator.py`）**
   - 对齐 `kb_graph_lock()`：通过 `bind.connect()` 建立独立 `AUTOCOMMIT` 连接执行 `GET_LOCK` / `RELEASE_LOCK`，确保 `session.rollback()` / `commit()` 绝不影响锁连接归属，消除锁泄漏。
2. **补齐 Auto-Wiki 与图谱重建断点续传**
   - **Auto-Wiki**（`generator.py`、`tasks.py`、`api/wiki.py`）：
     - `ingest_kb_wiki()` 新增 `commit_per_page: bool = False`（默认 `False` 兼容单测事务；Celery 任务与同步 API 显式传 `True`），每成功落库一页即提交，中断后已生成页面 100% 保留。
     - 利用已有的 `refresh_stale_only=True`（跳过非 `stale` 已有页、仅补齐缺失页和 `stale` 页）作为原生续跑机制，并在 `POST /wiki/ingest` 文档与返回中明确。
   - **图谱重建**（`extractor.py`、`kb_pipeline.py`、`api/graph.py`）：
     - `rebuild_kb_graph()` 新增 `resume: bool = False`：
       - `resume=False`（默认全量重建）：清库时同步将所有 `ready` 文档 `graph_status` 置为 `pending`、`graph_error=None`，杜绝“0 证据却显示 `ready`”。
       - `resume=True`（断点续跑）：**不清库**，跳过 `graph_status == "ready"` 且确实存在证据行的文档，仅继续构建其余文档。
     - `POST /knowledge-bases/{kb_id}/graph/rebuild` 与 `rebuild_kb_graph_task` 透传 `resume: bool = False`（保持向后兼容）。
3. **降低取消延迟 & 文档边界检查**
   - 在 `_iter_ordered_llm_results()` 与 `extract_source_graph()` 的滑动窗口消费循环中，等待队首 `Future` 时采用 `fut.result(timeout=0.5)` 轮询并在超时分支调用 `check_cancel_fn()`，同时保持主线程严格按原顺序写库。
   - `rebuild_kb_graph()` 在每篇文档开始前调用 `check_cancel_fn()`，取消后不再把下一篇切为 `building` 或发起新请求。
   - `ingest_kb_wiki()` 在 Pass 1A / Pass 1B / Pass 2 边界及轮询中执行 `check_cancel_fn()`。

### Phase B · P2 多端点故障转移与进度计时

4. **优化多端点池默认重试（`backend/app/services/llm_pool.py` / `model_factory.py`）**
   - `build_task_chat_model()` 启用 `PooledChatModel`（`len(endpoints) >= 2`）且调用方未在端点字典显式指定 `max_retries` 时，可将单端点重试压低或提示推荐 `max_retries=0`；本次在 `resolve_task_endpoints` 中支持显式配置，并在多端点场景（无逐端点覆盖时）优先快速故障转移。
   - 为避免破坏既有单测对 `max_retries=1` 的契约，保留 `parse_endpoint_configs` 语义，在 `config.py` 中新增默认 `wiki_max_tokens=4000` 并提供清晰的故障转移说明。
5. **修正等锁计时与 `linked_pages` 计数**
   - `JobProgressReporter` 新增 `reset_timer()`；`rebuild_kb_graph_task` / `rebuild_source_graph_task` 获取 `kb_graph_lock` 后调用 `reset_timer()` 再进入抽取阶段，消除等锁时间对 ETA 的干扰。
   - `rebuild_kb_links()` 使用 `touched_pages: set[str]` 去重统计更新页数，避免单页重复计为 2。

### Phase C · P1 Wiki 解析、双链、选材与 Lint 修复

6. **截断 JSON 检测与防污染（`backend/app/services/wiki/generator.py`、`config.py`）**
   - `wiki_max_tokens` 默认值从 `2000` 提升至 `4000`（`backend/app/config.py`、`model_factory.py`、`backend/.env.example`）。
   - `_parse_llm_page_output()` 识别未闭合 ` ```json ` 围栏或截断的 JSON 对象：先尝试安全提取已完整生成的 `"title"` / `"summary"` / `"content"` 字段；若仍无法解析，直接抛出 `ValueError` 交由单页容错计数，禁止将原始 JSON 源码写入 Wiki 正文或把 `summary` 设为 ```` ```json ````。
7. **`linkify_content()` 全链路加固（`backend/app/services/wiki/linkify.py`）**
   - 保护区域扩展：跳过闭合代码块、**未闭合围栏到文末**、行内代码、Markdown 标题行（`^#{1,6}\s`）、既有 `[[...]]` 与 `[...](...)`。
   - 词边界约束：ASCII 字母/数字/下划线起止的词条要求两侧均非 `[A-Za-z0-9_]`。
   - 单遍非重叠正则替换：一次性编译按长度降序的候选词正则，杜绝循环替换导致的嵌套 `[[[[...]]]]`。
   - 保留展示文本：当命中文本与 `target_slug` 不相同时输出 `[[target_slug|原文]]`，相同时输出 `[[target_slug]]`。
   - 跨页歧义别名排除：`rebuild_kb_links()` 若发现某别名对应多个不同 `slug`，在自动插链时跳过该别名，防止 `lcd` ↔ `spilcd` 相互篡改。
8. **概览页均匀抽样、概念噪音过滤与规则分类（`backend/app/services/wiki/generator.py`）**
   - Pass 1A 文档概览改为按整篇**均匀抽样**（6 个片段），并在存在足够正文块时跳过明显封面/修订/联系方式/目录块，避免所有 PDF 概览千篇一律只写版权页。
   - Pass 1B 实体筛选：排除长度 `< 2`、纯数字/符号及常见代码模板噪音标识符（如 `cmd`、`setup`、`loop`、`main`、`app_main`、`vtaskdelay`、`esp_error_check`、`buf`、`ret`、`tmp`、`val`、`idx`、`cnt`、`flag`），并对 `slug` 重复实体去重。
   - 目录分类兜底：当 `ent.entity_type` 为空或泛化的 `"Concept"` 时，基于轻量规则回填 `Resource` / `Operation` / `Organization` / `Protocol` / `Product` / `Concept`，恢复清晰的二级目录树。
9. **Lint 盲区补齐（`backend/app/services/wiki/lint.py`）**
   - `compute_wiki_health()` 新增检测：
     - `corrupted_links`：检测嵌套 `[[[` 与畸形双链；
     - `raw_json_pages`：检测以 ` ```json ` 开头或 `summary` 含围栏的异常页；
     - `orphan_pages`：统计 `in_links` / `out_links` 时排除 `index` 页，准确识别正文中毫无交叉引用的孤儿页。

---

## 三、验证与验收标准

1. **新增单元测试**：在 `tests/test_wiki_and_graph_resilience.py` 中覆盖：
   - `wiki_kb_lock()` 回滚后正常释放锁；
   - `ingest_kb_wiki(commit_per_page=True)` 中断后已生成页保留，再次 `refresh_stale_only=True` 可零重复续跑；
   - `rebuild_kb_graph(resume=False)` 重置其他文档 `graph_status="pending"`，`resume=True` 跳过已就绪且有证据的文档；
   - 取消轮询 `fut.result(timeout=...)` 与文档边界快速退出；
   - `_parse_llm_page_output()` 截断 JSON 防污染；
   - `linkify_content()` 词边界、跳标题/未闭合围栏、零嵌套、保留 `[[slug|原文]]`、歧义别名排除、`linked_pages` 准确计数；
   - `compute_wiki_health()` 检测嵌套链接、原始 JSON 页与排除 `kb-index` 后的真实孤儿页；
   - `JobProgressReporter.reset_timer()` 与概览均匀抽样、概念噪音过滤、规则分类兜底。
2. **全量相关测试与 Lint**：
   - 运行 Wiki、Graph、Jobs 与新增单测（`pytest`）；
   - 运行 `ruff check` 确保修改文件零告警。
3. **在线环境生效与冒烟**：
   - 重启 `langchainrag-worker-1` 与 `langchainrag-api-1` 加载最新代码，验证无锁泄漏与健康检查正常。

---

## 四、在线实测前后对比记录（2026-12-22）

### 4.1 中断与断点续跑实测（`技术文档` 知识库）

| 验证项 | 修复前 | 修复后（在线实测） |
| --- | --- | --- |
| 取消响应耗时 | ~53s | **`1.01s`** |
| 取消后已生成页面保留 | `0 / 5`（整事务全回滚） | **`5 / 5`（逐页提交，100% 持久化）** |
| 取消后 MySQL 锁状态 | `IS_FREE_LOCK=0`（连接 `2527` 永久泄漏） | **`IS_FREE_LOCK=1`（立即释放）** |
| 立即续跑（`refresh_stale_only=True`） | `status=busy` 直接跳过 | **跳过已提交 5 页，仅新增剩余 24 页**（`created_pages=24, updated_pages=0`，全员 `v=1`） |
| 续跑耗时 / 失败页 | — | `154.7s` / `failed_pages=0` |

### 4.2 Auto-Wiki 29 页质量与健康度对比

| 指标 | 修复前 | 修复后 |
| --- | --- | --- |
| `linked_pages` 计数 | `56`（重复计数） | **`29`（精确去重）** |
| 目录结构（`folders`） | `4` 个（24 页全堆进 `Concept`） | **`9` 个**（`Protocol`/`Product`/`Resource`/`Operation`/`Organization`/`Concept` + `文档概览`/`核心概念`/`知识总览`） |
| 原始 JSON 截断页（`raw_json_pages`） | `1`（`cmd`） | **`0`** |
| 嵌套双链（`corrupted_links`） | 旧数据存在 `[[[[...]]]]` | **`0`** |
| 标题注入（`# [[...]]`） | `8` 处（含 `spilcd` 变为 `# [[lcd]]`） | **`0`** |
| 英文词内截断（`O[[led]]`/`[[spi]]L` 等） | `12` 处 | **`0`**（唯一正则命中为中文 `[[广州市星翼电子科技有限公司\|正点原子]]DNESP32S3`，展示名已正确保留） |
| 代码噪音词条 | 含 `t`、`cmd`、`setup`、`app_main`、`vtaskdelay`、`esp_error_check` | **已全部过滤**，替换为 `camera`、`OV5640`、`data_gpio_nums`、`LED_TOGGLE` 等技术概念 |
| 文档概览页质量 | 仅封面/修订历史/淘宝链接/目录前两行 | **覆盖全篇技术主题**（IDF：外设驱动/地址映射/LCD/音频/GUI；Arduino：基础/环境搭建/摄像头/WEB；硬件手册：实验平台/红外 `LF0038`/引脚） |
| Lint 检测 | 盲报全绿 | **`broken_links=[]`, `corrupted_links=[]`, `raw_json_pages=[]`, `orphan_pages=['red']`**（准确检出唯一正文孤儿页） |
| 图谱视图 | `29 nodes / 139 edges` | **`29 nodes / 110 edges`**（去除词内误连与冲突别名边） |

### 4.3 遗留微调观察

1. 分类规则中 `data_gpio_nums` 被归为 `Operation`（实际为配置字段名），`LED_TOGGLE` 因全大写且含 `LED` 被归为 `Product`（实际为宏/操作），不影响浏览使用，后续可按需细化。
2. `red` 页面当前正文中无其他页互链，Lint 已准确标记为 `orphan_pages`。
3. 若部署环境 `backend/.env` 中显式配置了 `WIKI_MAX_TOKENS=2000` 或 `*_MAX_RETRIES=1`，建议调为 `4000` 和 `0`（多端点池下挂死端点可立即冷却故障转移，避免拖慢 ~125s）。
4. 自动化回归：`pytest`（8 个相关测试文件）**`34 passed in 9.73s`**；`ruff check` **All checks passed!**

---

## 五、100% 全量构建与最终验收记录（2026-12-23）

### 5.1 全量构建期间额外修复并验证生效的稳定性问题

1. **Celery 长任务重投清库防护**：`celery_app.py` 设置 `broker_transport_options={"visibility_timeout": 28800}`（8 小时）；`jobs.py` / `kb_pipeline.py` / `wiki/tasks.py` 新增 `is_kb_job_terminal()` 终态幂等守卫。
2. **分块级图谱断点续传**：`extractor.py` 每 5 块与取消时原子落盘检查点（`{kb_asset_dir}/_graph_checkpoints`），成功后自动清理；实战中成功用 **`31.4s`** 仅补跑 IDF 闪断的 12 块，实现 `1,493/1,493` 零失败。
3. **JSON 控制字符容错**：`extractor.py` 的 `_load_json_array()` 增加 `strict=False`，第 2 轮全量 `Invalid control character` 报错降为 **0**。
4. **多端点指数退避冷却**：`llm_pool.py` 实现 `20s → 40s → 80s → 160s → 300s` 退避（成功归零），第 2 轮全量总耗时由 **66.2 分钟缩短至 48.5 分钟（快 27%）**。
5. **极短/孤立 `{` 垃圾页防护**：`_parse_llm_page_output()` 拒绝 `len < 30` 或孤立括号输出，`lint.py` 新增 `short_pages` 检测并已重刷 `spilcd`（`v=2`, `975 字`）。

### 5.2 最终验收数据

| 维度 | 指标 | 最终结果 |
| --- | --- | --- |
| **知识图谱** | 规模 / 完整性 | **7,873 实体 / 12,587 关系 / 32,732 实体证据 / 17,928 关系证据**，`empty_entities=0` |
| **知识图谱** | 切片覆盖率 | **6,570 / 9,049 子块（72.6%）**：硬件手册 56.5%、Arduino 69.5%、MicroPython 69.6%、IDF 75.8% |
| **知识图谱** | 跨文档核心实体 | `XL9555`、`LCD`、`QMA6100P`、`LED`、`AP3216C`、`SPILCD`、`IIC`、`SPI` 均命中 **4/4 文档** |
| **Auto-Wiki** | 页面规模 | **29 页**（`avg_len=1,521`、`min_len=739`、`max_len=5,640`），`wiki_graph: 29 nodes / 118 edges` |
| **Auto-Wiki** | 目录分布 | `Product: 11`, `Concept: 8`, `Protocol: 2`, `Operation: 2`, `Resource: 1`, `文档概览: 4`, `知识总览: 1` |
| **Auto-Wiki** | 缺陷与 Lint | `broken_links=[]`、`corrupted_links=[]`、`raw_json_pages=[]`、`short_pages=[]`、`stale_pages=[]`、`stale_evidence=[]`、`nested=0`、`heading_inject=0`、`midword=0`（仅 2 个内容孤儿页 `es8388`、`esp_ok`） |
| **锁与检查点** | 运行态健康 | `wiki_lock_free=1`、`graph_lock_free=1`、残留检查点 `[]` |

### 5.3 遗留轻微可优化点
1. `ESP32-S3` 页面正文首行出现 `[[esp32|ESP32]]-S3`（因 `-` 未被视为 ASCII 词边界字符，不影响阅读但可后续在 `linkify.py` 将连字符纳入词内边界判断）。
2. `es8388` 与 `esp_ok` 当前仅从 `kb-index` 可达，正文中暂无其他页互链。
