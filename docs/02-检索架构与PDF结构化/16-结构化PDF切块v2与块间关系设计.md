# 16 · 结构化 PDF 切块 v2 与块间关系设计（调研 + 实施计划）

> 状态：已确认方案，本页保留调研与原始设计；命令、实际行为与验证以入库操作文档为准。
> 范围：`backend/app/services/structured_*`（结构化 PDF 路径）+ 检索期关系扩展
> 语料基准：`pdf_analysis/out`《正点原子 DNESP32S3 · LVGL 移植教程》31 页
> 目标：**丢开现有切块规则**，按 PDF 内容本身决定 文本 / 图片 / 表格 / 代码块 各自怎么切，并把它们之间的关系显式保留、在检索期用起来。

---

## 0. 结论摘要

1. v1 的核心缺陷不是"块太大/太小"，而是**块之间没有关系**：`title_path` 只是字符串、caption 被吞进目标块、`lead_in` 只存在于 `tables.normalized.json` 而没进块、代码超预算直接退化成不可检索的 reference 字符串（`structured_chunker.py` 的 `code_reference`）、无 caption 的图只有 `"[Image]"` 三个字。
2. v2 引入四层模型：**Section（小节树）→ Atom（原子：段/表/码/图）→ Edge（显式关系边）→ Chunk（parent 上下文窗口 / child 检索单元）**。
3. 切块规则按类型分而治之：**文本=句子组包**、**表格=行组+表头复制**、**代码=语法单元下钻**、**图片=caption 锚定的复合原子**；四类都遵循同一条硬约束：**永不产生"不可检索"的块**。
4. 关系以 `source_metadata.relations`（JSON）承载，另加 **2 个可索引列** `section_key` / `doc_order`（Alembic 一条 revision），不新建边表。
5. 检索期按边扩展（默认开、可关）：命中 child → 补齐引导句 / 表头 / 同节图表 / 邻块，在 `retrieval_budget_chars` 内注入，不增加向量召回次数。

---

## 1. 调研：语料画像（全部有代码/数据支撑）

`elements.json`：31 页，323 个元素，`toc` 21 条。类型分布：

| type | 数量 | 结构要点 |
|---|---|---|
| paragraph | 184 | 中位 27 字、均值 55、p90 130、最大 484；**混入大量非段落内容**（见 §2.1） |
| caption | 39 | 23 个 `图X.Y.Z` + 16 个 `表X.Y.Z`，编号**不唯一**（`图2.2.11` 出现两次） |
| image | 26 | 1 个页眉 logo（`repeating_decor`，31 次放置）+ 1 张封面 + 3 张无 caption + 21 张有 caption |
| code | 23 | 共 334 行 / 9674 字符、最大 78 行；7 条跨页链（2–3 段） |
| heading | 21 | 与 `toc` 21 条 **1:1**，level 1/2（解析自 PDF 书签，不是字号启发式） |
| table_region | 18 | 已被 `tables.normalized.json` 的 17 张逻辑表覆盖（1 张跨页表占 2 个 region） |
| banner | 12 | 封面大标题 + 页脚（y=504「本教程适用于正点原子DNESP32S3 开发板」） |

关系侧信号（决定性事实）：

- **数值交叉引用几乎不存在**：全文档只有 2 处正文出现 `表X.Y.Z` 形式的引用（p6 的「具体如表1.1.2 所示：」「具体如表1.1.3 所示：」）。**因此"保留关系"不能靠"如图X"这类提及来建边**，必须靠结构（大纲/小节）、相邻性、caption 绑定、引导句。
- **非编号指引很多**：`如下表|见下表|下表所示|见表` 14 处（全是引导句）、`如下所示` 16 处（多为代码引导句）。
- `tables.normalized.json` 已给出 17 张表的 `caption` / `section`(16/17) / **`lead_in`(12/17，逐字引导句)** / `header` / `rows[role=header|group|data]` / `cell_sources[bbox]` / `continuity{junction}`：**关系素材已经躺在解析产物里，只是没有进块**。
- `code_continuity.json` 7 条链有 `block_id` / `pages` / `parts[band_y0,band_y1,balance]` / `text`，但**没有语言、没有清单编号、没有标题**；代码的语义线索只有相邻引导句。
- `images.json` 27 条：`xref/file/pages/bboxes`，**没有 caption、没有图号、没有 OCR/vision 文本**；`pdf_analysis/out/vision/` 只有渲染出的 PNG，**没有任何 JSON/TXT**（即视觉理解尚未落地）。

### 1.1 元素顺序与真实版面（据 p5/p6/p25 逐元素核对）

典型「图组」：`引导句（…如下图所示：）→ image → caption（图X）→ 回指句（上图中，…）`
典型「表组」：`引导句（…具体如表X 所示）→ table_region → caption（表X）→ 回指句（上表中，…）`
典型「码组」：`引导句（…如下所示：，常在前一段末尾）→ code（可跨页）→ 回指/后续段`

p25 特例（**没有 raster 图，图是矢量绘制的**）：段 199（引导句，结尾「如下图所示：」）→ 段 200–203 是图内文字（`X`、`Y`、`旋转后显示`、`原始显示`，长度 ≤6、无句末标点、夹在 y=143..303）→ caption 204「图2.3.3.1 X 与 Y 轴调转」（**孤 caption，没有任何 image 元素与之对应**）→ 段 205（回指句，末尾又带下一段代码的引导句）。

p14→p15：页末段尾挂着子标题「2．使能 music demo」，正文从下一页开始 —— **子条目跨页**。

---

## 2. 调研：v1 现状的具体缺陷（逐条对应代码）

### 2.1 元素归类错误（导致噪声进向量库）

| 现象 | 证据 | v1 行为 |
|---|---|---|
| 目录页 21 行被识别成 paragraph | p4 元素 18–38，形如 `1.1 LVGL 源码下载 ...... 5` | 作为普通 prose 切块入库，与正文重复 |
| 章节首页的目录清单 | p5 元素 41–46、p16 元素 121–127 | 同上 |
| 图内文字被识别成 paragraph | p25 元素 200–203（`X`/`Y`/`旋转后显示`） | 独立成 child 入库（垃圾召回源） |
| 子标题被吞进上一段末尾 | p17 段尾「…尝试将该宏置1。2. 内存设置」 | 子标题与上一段混为一个块，小节结构丢失 |
| 页眉 logo 被当成 image | xref 18，31 次放置，`repeating_decor=true` | 26 个 image 块里混 1 个装饰图 |
| 跨行碎片段落合并残缺 | 段 143 以「颜色，如果…」开头（头缺了）、段 87 以「调函数的参数…」开头 | 直接入库，句子不可读 |

### 2.2 切块策略缺陷

| 位置 | 问题 | 后果 |
|---|---|---|
| `structured_chunker._spans` 的 `code_reference` | 代码超预算且无法安全按 unit 切时，**正文不入索引**，只写 `"Code reference: element:80 [0:9000]"` | 78 行、跨 3 页的核心代码**检索不到** |
| 同上 `table_row_reference` | 表头行放不进预算时同理退化成 reference | 大表整表失踪 |
| `image` 的检索视图 | 无 caption 的图文本退化为 `"[Image]"`（p3 三张图 `title_path` 为空） | 该块向量无意义 |
| `chunk_structured` 的 parent | **一个 StructuredBlock 一个 parent**，parent 永远孤立 | 上下文只有单块，含「上图中/上表中」的回指句拿不到所指对象 |
| `_retrieval_view` 的 prefix | caption/标题前缀仅在"能放得进预算"时注入 | 预算紧张时定位信息静默丢失 |
| caption | `structured_bundle._attach_captions` 把 caption **删块并入目标**，块类型信息丢失 | 无法回答"图1.1.2 的图注"；孤 caption（p25 图2.3.3.1）退化成 1 个裸 caption 块 |
| 全流程 | `lead_in`（表）/ 引导句（图、码）**没有任何代码读取** | 检索「屏幕旋转的代码怎么写」只能靠代码正文碰运气 |
| 全流程 | 无 `prev/next`、无 `section_id`、无 `group_id`（列表组） | 检索期无法做邻块扩展、无法整组返回「(1)(2)(3)(4) 四步」 |

### 2.3 检索侧现状（决定"关系"存了能不能用）

`retrieval_service.hybrid_retrieve`：dense+sparse → `rrf_fuse` → top_k child → `_expand_parents`（按 parent 去重、保留最佳代表、累积 `hit_child_seqs/matching_views`）→ `merge_with_budget`（结构化 parent 不硬截断）。**全程没有任何邻块/关系查询**；`_context_header` 固定为 `【文件名 · 父块#N · 第M页】`。

---

## 3. 设计原则

1. **关系先于切块**：先建图（谁属于哪节、谁是谁的引导句/图注/回指对象、谁和谁连续），再决定切哪里 —— 块边界永远落在图的边上或原子内部，不横切一条边。
2. **原子不可分，块可组装**：段落/逻辑表/逻辑代码块/图是原子（可带 `units`），parent 是原子的连续窗口，child 是原子内部的检索单元。
3. **零黑洞**：任何内容都必须有可检索表示；宁可截断并标注 `truncated=true`，也不产出 `*_reference` 空壳。
4. **可回溯**：每个 child 必须能映射回 `(page, bbox)` 或 `(block, char_span)`，且映射关系落库（沿用 `Locator`）。
5. **不确定就标注，不猜**：编号不唯一、caption 缺失、图内文字可疑 —— 一律打 `flags` 而不是静默丢弃或臆断。

---

## 4. 文档模型（四层）

```
DocumentGraph
├─ sections: [Section]            # 小节树，来自 heading+toc（21 个 + 前言伪节）
├─ atoms:    [Atom]               # 原子，按 doc_order 全序
└─ edges:    [Edge]               # 显式关系

Section: key(str) / number(str|None) / title(str) / level(int) / parent_key(str|None)
         path(str)                # "LVGL 系统移植 / 1.1 LVGL 源码下载"
         start_order, end_order   # 覆盖的原子区间，便于整节扩展

Atom:    atom_id(str)             # 稳定：kind+内容指纹+序号，不用列表下标
         kind: prose|table|code|figure|listitem|toc|decor
         text(str)                # 规范化后的干净正文（不含目录/页眉）
         units(tuple)             # 表格行 / 代码语法单元 / 句子，切分只允许落在 unit 边界
         sources(Locator[])       # 多页/多 band
         section_key
         order(int)               # 文档全序
         attrs(dict)              # kind 专属：表 header/rows/continuity；码 language/continuity；图 file/xref/figure_text
         flags(list)              # caption_missing / suggested_number / merged_fragment / truncated ...

Edge:    src_atom, dst_atom|dst_section, type, weight, evidence(str)
```

**破坏性变更点**（必须同时改测试）：`StructuredBlock.key = f"element:{index}"` 改为内容指纹式稳定 id；`prose` 不再混杂目录/页眉/图内文字；`caption` 不再是"被删除的块"，而成为目标的 `attrs.caption` + 一条 `caption_of` 边（并保留 `role=caption` 的可选独立视图）。

---

## 5. 归一化规则（R1–R10，实现为 `pdf_document_model.py` 的纯函数）

| 编号 | 规则 | 判据（保守，全部有样例） | 处置 |
|---|---|---|---|
| R1 | 装饰元素抑制 | `images.json.repeating_decor=true`；banner 出现在 ≥3 页同一 y 带 | 归 `decor`，不入索引，保留 `page/bbox` 供渲染 |
| R2 | 目录区抑制 | 连续元素文本匹配 `/\.{5,}\s*\d+$/` 或与 `toc[].title` 归一后相等，且位于首个 heading 之前或所在页有 ≥5 行此形态 | 合并为一个 `toc` 原子，**不入向量库**（元数据可用） |
| R3 | 子标题剥离 | 段落文本尾出现 `(。|；|：)\s*((\d+)\.\s|（(\d+)）|\((\d+)\))` 时按该锚点切开 | 尾段成为独立 `listitem` 原子；原段保留前半 |
| R4 | 跨页碎片合并 | 相邻段落同页、`gap ≤ 6pt`、`x0` 差 ≤ 12pt、前段无句末标点、后段不以列表标记/编号开头 | 合并为一个 prose 原子，`flags+=merged_fragment`，sources 记两段 |
| R5 | 跨页续接 | 段在页尾无句末标点，且下一页首个段落不以缩进/编号开头 | 合并并记 `cross_page_continuation` 边（本语料 0 例，规则留作通用保护，触发时记 log） |
| R6 | 图内文字吸收 | 元素为 paragraph 且 `len(text) ≤ 12` 且无句末标点，且落在「上一文本原子底部 ~ 其下 caption 顶部」带内 | 并入该图的 `attrs.figure_text`（`图内文字: X / Y`），**不独立成块** |
| R7 | 孤 caption 合成图 | caption 以 `图` 开头但无 image 元素绑定，且其上方带内存在图内文字或空白区 | 生成 `figure` 原子（`source=synthetic`），文本 = 图号+caption+图内文字+引导句 |
| R8 | 表/图 caption 绑定 | 图：同页、caption 在下方、`gap ≤ 15pt`、`图\s*\d`、中间无正文；表：`tables.normalized.json` 的 `caption`/`caption_source.bbox` 精确相等 | 建 `caption_of` 边，caption 文本进目标原子 `attrs` 与前缀；表沿用 artifact 已合并的跨页逻辑 |
| R9 | 编号解析 | `图X.Y.Z` / `表X.Y.Z` / 标题 `1.2.3` | 解析出 `number`（**仅用于展示与软引用，不当作唯一键**——本语料存在 `图2.2.11` 重号） |
| R10 | 小节归属 | heading 栈 + `toc[].page`；首个 heading 之前的内容归伪节 `§front`（标题「文档前言/封面」） | 保证**任何原子都有 `section_key`**，杜绝空 `title_path` |

---

## 6. 四类切块规则

统一约定：`child_budget` 沿用 `--child-budget`（默认 512，单位是 **UTF-8 字节**，≈170 汉字 —— 这个预算对本语料很宽松，p90 段 130 字）。所有 child 的 `content` = `定位前缀 + 正文片段`，`source_locations` 记录精确 `Locator`。

### 6.1 文本（prose / listitem）

- 切分单位：**句子**（`。！？；` 与 `：` 后紧跟换行/编号处，括号与引号内不切）。段落 ≤ 预算 → 1 child（`text_paragraph`）。
- 段落 > 预算 → 句子组包到预算（`text_sentences`），**重叠 = 1 句**（不是 50 字符）；单句仍超预算 → 独占 1 child，`flags+=oversize`（**不硬切字符**，保住可引用性）。
- 定位前缀（进向量，不计入"正文必须连续"的约束）：`§小节路径 › [图/表编号] `；若该段是回指句（R-回指，见 §7），前置**被指对象的 caption**（如「上图中…」→ 前缀补「（指 图2.3.3.1 X 与 Y 轴调转）」）。
- **列表组**：连续 `(1)(2)…` / `①②` / `1. 2.` 且同 section、无图表插入 → 每项 1 child，共享 `attrs.group_id`，首个 child 额外带组首句；检索命中任一项时按 `group_id` 整组上浮（见 §9）。

### 6.2 表格（table）

- 原子单位：**逻辑表**（17 张；跨页表按 `continuity.junction` 合并，`sources` 记录两页 bbox）。
- child 组装：
  - 前缀恒为 `表caption（编号）｜表头行` —— **表头永不被切断**（`repeat_context` 的强化版：不再"放得下才注入"，而是**必须**注入；放不下就把表头做短化 `列1|列2|…` 并标 `flags+=header_abbrev`）。
  - 数据行按 **`role=group` 行天然分段**：一个 group row 开启新 child；同组数据行累积到预算；group 名进前缀。
  - 表尾 child 追加 `（第 n–m 行 / 共 N 行）`。
- 小表（整表 ≤ 预算）→ 1 child `table_whole`。
- **绝不**丢表头、**绝不**把 group row 甩给上一 child；单行超预算 → 该行独占并标 `flags+=wide_row`。
- 每行的 `cell_sources[].bbox` 已存在 → child 落 `row_bboxes`，前端可**行级高亮**。
- 兜底：任何情况都产出可检索文本（禁止 `table_row_reference`）。

### 6.3 代码块（code）

- 原子单位：**逻辑代码块**（`code_continuity` 链合并，23 个 / 7 条跨页链）。
- 切分（下钻，四级）：
  1. 整块 ≤ 预算 → `code_whole`。
  2. 否则按**语法单元**：预处理器段落、`/*…*/` 或 `/**…*/` 注释块、顶层函数/结构体定义（用 `parts[].balance` 与花括号配对）、`#if/#endif` 块；组包到预算（`code_units`），每 child 标 `[L首-L尾]`。
  3. 单元仍超预算 → 按其内部嵌套花括号层级下钻一次；再超 → 行窗口切分，但**每窗必带**：所属函数签名（向上回溯到最近的顶层声明首行）+ 行号区间。
  4. 极端兜底 → 头 n 行 + `…（省略 m 行，见父块）` + 尾 k 行，`flags+=truncated`（**可检索、可引用**，父块仍保留全文）。
- **每个代码 child 的前缀必带**：`语言猜测（.c/.h→C）｜用途句（来自 lead_in 引导句首句，最多 32 字）｜块标识（文件或函数名，无则 "代码块#k"）｜[Lx-Ly]`。这是本语料里代码唯一可被自然语言命中的途径（`具体源码如下所示：`）。
- 跨页：`sources` 逐页记 band（y 带），引用时页码显示 `p7–p9`。

### 6.4 图片（image / figure）

- v2 **不接视觉模型**（`vision/` 目录只有 PNG，没有任何描述产物；接入属于独立任务，见 §12 后续项）。图片原子 = **caption 锚定的复合体**：
  `索引文本 = 图号+图注 ｜ 小节路径 ｜ 引导句 ｜ 图内文字（R6/孤图 R7） ｜ [Image p{n}]`
- 切块：**1 图 = 1 child，永不再切**；`attrs` 携带 `file/xref/pages/bboxes`，供前端直接渲染原图并高亮位置。
- 无 caption（p3 三张）：仍建原子，文本 = 小节路径（R10 保证非空）+ 引导句 + `未命名插图 p3#2`，`flags+=caption_missing`。
- 孤 caption（图2.3.3.1）：按 R7 合成 figure 原子，`source=synthetic`，图内文字作正文。
- 预留 `attrs.vision_desc`：将来产出视觉描述时**只改前缀**，不动切块与关系（接口已定，见 §11 P6）。

---

## 7. 关系边（"保留关系"的具体交付物）

| type | 含义 | 建边依据 | 检索期用途 |
|---|---|---|---|
| `belongs_to` | 原子 → 小节 | R10 heading 栈 | 前缀、context 排序、同节扩展 |
| `next_to` | 文档序相邻原子 | `doc_order` | 邻块扩展（p→p+1） |
| `lead_in_of` | 引导句 → 图/表/码 | 表：`tables.lead_in`；图/码：目标前一段的**末句**，模式 `如下(图|表|所示)|见下(图|表)|具体如下|：$`，且目标紧随（gap ≤ 24pt 或跨页首元素） | 目标 child 前缀注入用途句；命中原段时反向拉目标 |
| `caption_of` | caption → 图/表 | R8 | caption 编号+文本进前缀；`图X` 命中直达目标 |
| `back_ref_to` | 回指句 → 图/表 | 段首 `上图|由上图可知|上表中|该表|该图|上图中|上表中` + 最近一个同类原子（其间无新图/表） | 让「上表中的内容都是与移植相关的…」这类句子拿到它回的 **表1.1.3** |
| `number_ref_to` | 正文显式编号引用 → 目标 | `如图X/表X` 且编号唯一（重号则**不建边**并记 flag） | 精确跳转 |
| `continues` | 同逻辑原子的多页片段 | code continuity / 表 junction | 引用页范围、父块视图 |
| `group_member` | 列表项 → 组 | §6.1 列表组 | 整组上浮 |
| `figure_text_of` | 图内文字 → 图 | R6 | 并入前缀，不单独检索 |

**存储策略**：

- `source_metadata.relations`：`{section:{key,number,title,path}, order, prev_atom, next_atom, lead_in, caption:{text,number}, back_refs:[…], number_refs:[…], group_id, continues:[…]}` —— 供 context 拼装、前端展示、调试。
- **新增 2 列**（可索引，避免全表扫 JSON）：`document_chunk.section_key VARCHAR(200)`、`document_chunk.doc_order INT`，加复合索引 `(document_id, section_key, doc_order)`。
- **不建 edge 表**：本规模（单文档 ≤ 数千块）用 JSON + parent 内相邻块查询足够；若将来要跨文档图谱再迁移。

---

## 8. 父子结构

- **parent = 小节内的原子窗口**：同 `section_key` 内连续原子累积 ≤ `parent_budget`（沿用 1200 字节；不跨小节、不切原子）。
  - parent 视图 = 各原子按其"可读视图"拼接（表=整表、码=全文、图=caption+引导句、段=原文），块间空行分隔。
  - 相邻 parent **共享 1 个重叠原子**（首/尾），`flags+=overlap_atom`（这是 docs/11「parent overlap=0」的**有意修订**，理由：小节内窗口切点处语义断裂，1 原子重叠比字符重叠便宜且不重复入库——**需你确认**）。
- **child = 检索/引用单元**（只有 child 进 Milvus，沿用 docs/11 决定）：`source_metadata` 带 `atom_id/section_key/doc_order/strategy/char_span/source_locations/relations`，`block_type` 用新枚举 `prose|listitem|table|code|figure`。
- 数量预估（本语料）：parent 约 90–120（小节窗口）替代现在 284 个"一原子一父块"；child 约 260–320。

---

## 9. 检索期关系扩展（`relation_expand`，默认开，可关）

在 `hybrid_retrieve` → `_expand_parents` 之后、`merge_with_budget` 之前插入 `_expand_relations`：

1. 对每个入选 child，按 `relations` 收集候选：
   - `lead_in`（前缀缺失时补一句）→ **权重最高**；
   - 同一 `atom_id` 的其它 child（同行组表的相邻行组、长代码的相邻单元）→ 仅取 1 个相邻；
   - `back_refs` / `number_refs` 指向的原子 → 取其 caption/首行（≤120 字）；
   - `group_id` 同组成员 → 整组补齐（≤4 项）。
2. 候选按 `(是否必补, 融合排名)` 排序，在 `retrieval_budget_chars` 剩余额度内注入；**不发起新向量检索**，只走一次 DB `IN` 查询（`document_chunk` 按 `parent_id`/`atom_id`）。
3. 新增配置：`relation_expand_enabled: bool = True`、`relation_expand_max_blocks: int = 4`、`relation_expand_min_chars: int = 120`。
4. `_context_header` 扩为 `【文件名 · §小节路径 · 父块#N · 第M页】`（qa_service 的 SYSTEM_PROMPT 引用格式同步改）。

---

## 10. 实施计划（P0–P6，可分批评审）

| 阶段 | 交付物 | 关键文件 | 验收 |
|---|---|---|---|
| P0（已完成） | 调研 + 本设计 | `docs/16-...md` | 本文 |
| P1 | 文档图构建 | 新增 `backend/app/services/pdf_document_model.py`（R1–R10、建边）；新增 `tests/test_pdf_document_model.py` | 单测：目录被抑制、p25 合成图、p17 子标题剥离、图2.2.11 重号不打边、每个原子 `section_key` 非空 |
| P2 | v2 切块器 | 重写 `backend/app/services/structured_chunker.py`（保留 `Locator`/`ParentChunk` 契约），`CHUNK_RULE_VERSION="structured-v2"` | 单测：无 `*_reference` 策略产出；超预算代码仍可检索；表头必在；child 全序连续 |
| P3 | 落库与元数据 | `migrations/versions/<new>_section_graph.py`（+`section_key`,`doc_order`,索引）、`backend/db/models.py`、`structured_ingest.py`（填入两列、指纹随规则版本变）、`schema.py`（`ChunkOut` 增 `section_key/doc_order`，**字段只能追加不能改序**） | `alembic upgrade head`；`ingest_structured_pdf --write --replace` 后 `chunk_count` 与 child 数一致 |
| P4 | 检索期关系扩展 | `backend/app/services/retrieval_service.py`（`_expand_relations`）、`backend/app/config.py`（3 个新配置）、`qa_service.py`（context header + SYSTEM_PROMPT） | 单测：flag 关=行为与今日一致；开=「上表中…」能带回表 caption |
| P5 | 评测与验收 | 新增 `backend/scripts/eval_chunk_v2.py`（14 条基准查询，输出命中/引用正确率）、`docs/17-v2切块验收报告.md` | 基准查询表见 §11；v2 对比 v1 基线记录 |
| P6（可选，后续） | 图片视觉描述 | `pdf_analysis/scripts/vision_probe.py` 产出 `images.vision.json`；`pdf_document_model` 只读 `attrs.vision_desc` | 有描述后图片召回率提升可量化 |

**测试影响面（必须同步改）**：`tests/test_structured_bundle.py`（块清单变化）、`tests/test_structured_chunker.py`（策略名/预算注入）、`tests/test_structured_ingest.py`（parent/child 计数断言）、`tests/test_block_source.py`（legacy 路径断言不变，但 `_context_header` 若改需同步）、`tests/test_retrieval_service.py:23-32`（`ParentBlock` 按位置构造 —— 新字段一律**追加在末尾并带默认值**）。

**回滚**：`CHUNK_RULE_VERSION` 是指纹的一部分，回退代码 + `--replace` 即可重建为 v1；新增两列 nullable，`alembic downgrade` 安全。

---

## 11. 验收基准（14 条，覆盖四类 + 三类关系）

| # | 查询 | 期望命中 | 考察 |
|---|---|---|---|
| 1 | LVGL 源码在哪个仓库下载 | p5 引导句段 + URL | 文本 |
| 2 | 图1.1.2 展示的是什么 | 图原子（caption 绑定） | 图 + caption_of |
| 3 | 表1.1.1 里 examples 文件夹的作用 | T02 group 行 child | 表行组 |
| 4 | lvgl-release-v8.3 中 src 文件夹包含什么 | T03 | 表+编号 |
| 5 | 屏幕旋转的代码怎么写 | code 206 + 引导句 205 | 码 + lead_in |
| 6 | lv_disp_set_rotation 的参数 | 2.3.4 API 表行 | 表 |
| 7 | 注册显示驱动的步骤 | 列表组 (1)–(4) | group_member |
| 8 | sw_rotate 标志怎么用 | code 206 + 段 199 | 码 + 回指 |
| 9 | 纯软件旋转的内存开销 | 段 205 | back_ref |
| 10 | X 与 Y 轴调转的示意图说明 | 合成图原子（无 raster） | R7 |
| 11 | 如何使能 Music Demo 的字体 | 图1.5.1 + 段 | 图 |
| 12 | LVGL 时基怎么实现 | 2.5 节 + 代码 | 小节窗口 |
| 13 | 跨页那段 #include 代码 | 跨页 code（p13–p14） | continues |
| 14 | 那张排在 2.3.4 的 API 表最后几行 | 表尾 child（含行号） | 表尾定位 |

评测脚本输出：每条查询的 top-5 命中 `atom_id/kind/page`、是否主目标命中、引导句/表头是否随块出现、拼装 context 字符数与截断情况。

---

## 12. 风险与已知限制

1. **无视觉理解**：图片只能靠 caption + 图内文字 + 引导句召回；纯截图类问题（「这个界面在哪设置」）仍难。P6 解决。
2. **编号重号**：`图2.2.11` 重复 → 编号不做唯一键，`number_ref_to` 在歧义时不建边（宁缺勿错）。
3. **解析层缺陷不可在切块层修复**：段 87/143 头部缺失属 extract 层问题，v2 只能 `flags+=fragment_suspect` 标注。
4. **parent 窗口与既有决策冲突**：docs/11 记 "parent overlap=0 / 一父块一原子"，v2 改为"小节窗口 + 1 原子重叠"，属有意修订，需在 docs/11 追加勘误条目。
5. **目录页不入库**：若有"目录/大纲"类问答会失效（可接受，目录信息在 `toc` 元数据里）。
6. 更换 `CHUNK_RULE_VERSION` 会让现有结构化文档全部需要 `--replace` 重建（预期行为）。

---

## 13. 需要你确认的 4 个决策（括号内为我的默认）

1. **改动范围**：只重做结构化 PDF 路径（默认：是）。legacy `chunker.chunk_blocks` / 纯文本路径本轮**不动**，仅保留兜底。
2. **图片**：本轮不接视觉模型，图片靠 caption+图内文字+引导句（默认：是）；视觉描述留 P6、接口预留。
3. **关系存储**：`source_metadata.relations` JSON + 新增 `section_key` / `doc_order` 两列（默认：是）；不建 edge 表。
4. **检索期关系扩展**：实现，配 `relation_expand_enabled=True` 默认开启（默认：是）；如你希望先"只入库不动检索"，把默认值改成 False 即可。
5. **附加确认**（第五条，但只影响一处）：parent 改为"小节内原子窗口 + 1 原子重叠"，取代"一原子一父块"（默认：是）。
