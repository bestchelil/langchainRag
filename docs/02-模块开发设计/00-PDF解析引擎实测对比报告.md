# PDF 解析引擎实测对比报告（Phase 0）

> 实测时间：2026-12-09  
> 对照服务：本机 Docker `WeKnora-docreader-dev`（`wechatopenai/weknora-docreader:latest`，版本 `0.9.1`，commit `71c32af`，gRPC `127.0.0.1:50051`）

---

## 一、评测样本与参评引擎

### 1.1 实测样本（来自 `backend/data/upload/`）
1. `176beb5643cb4dcbb55d7c5f8ede9f65.pdf`：5 页，664 KB（使用前必看说明，含修订历史表与图片）
2. `bb1e8e9de59c45779d3f0646fedd8faf.pdf`：24 页，2,817 KB（DNESP32S3 硬件参考手册，含目录、表格、图片）
3. `38bc19f4b5114fbf8110699c3866c7f2.pdf`：31 页，1,303 KB（正点原子 LVGL 开发教程，含目录、标题、C 代码块、图片）

### 1.2 参评方案
- **旧 `extractor.extract_blocks` + `layout_grouping`**：PyMuPDF `get_text("dict")` + 字体/正则启发式分类（`text`/`image`/`title`/`code`）+ 同页分组
- **现 `unified_parser._parse_pdf_local`**：PyMuPDF `get_text("text")` 纯文本逐页拼接
- **旧 `pdfchain`（`unstructured hi_res` + OCR）**：`backend/pdfchain/facade.py`
- **WeKnora `docreader`（`builtin`）**：官方 gRPC 默认引擎
- **WeKnora `docreader`（`opendataloader`）**：官方 gRPC 结构化表格/版面引擎
- **WeKnora `docreader`（`markitdown`）**：官方 gRPC MarkItDown 引擎

---

## 二、实测数据对比

### 样本 1：`176beb5643cb4dcbb55d7c5f8ede9f65.pdf`（5 页）

| 引擎 | 耗时(s) | 字符数 | `SourceBlock`/Span | 抽取图片字节 | 标题/代码块/表格表现 |
| --- | --- | --- | --- | --- | --- |
| 旧 `extractor.extract_blocks` | 0.135 | 1,633 | 43 块（含 `bbox`） | 0（仅占位） | 无 Markdown 输出 |
| 现 `unified_local_pymupdf` | 0.017 | 1,618 | 5 页级 Span | 0 | 无标题/无代码/无表格 |
| 旧 `pdfchain` | 3.563 | — | — | — | **失败**：`ModuleNotFoundError: No module named 'pdfminer'` |
| WeKnora `docreader (builtin)` | 2.670 | 1,996 | **40 个精确 `pdf` 块** | **4 张** | 2 个 `#` 标题，修订历史为文本排列 |
| WeKnora `docreader (markitdown)` | 0.399 | 1,611 | 0 | 0 | 无标题/无图片/表格散落 |
| WeKnora `docreader (opendataloader)` | 2.644 | 1,762 | 0 | **11 张** | 6 个 `#` 标题，**还原标准 Markdown 表格** `\|版本\|日期\|修改内容\|` |

### 样本 2：`bb1e8e9de59c45779d3f0646fedd8faf.pdf`（24 页）

| 引擎 | 耗时(s) | 字符数 | `SourceBlock`/Span | 抽取图片字节 | 关键特征 |
| --- | --- | --- | --- | --- | --- |
| 旧 `extractor.extract_blocks` | 0.453 | 21,728 | 307 块（含 `bbox`） | 0 | 识别 40 个 `title`（含目录点线行）、53 个图片位置 |
| 现 `unified_local_pymupdf` | 0.074 | 21,859 | 24 页级 Span | 0 | 纯文本 |
| WeKnora `docreader (builtin)` | 1.759 | 24,575 | **348 个 `pdf` 块** | **29 张** | 6 个 `#` 标题，图片引用与精准坐标齐全 |
| WeKnora `docreader (markitdown)` | 2.290 | 22,053 | 0 | 0 | 纯文本分页符 `\f` |
| WeKnora `docreader (opendataloader)` | 5.423 | 22,961 | 0 | **53 张** | 25 个 `#` 标题，修订历史还原为标准 Markdown 表格 |

### 样本 3：`38bc19f4b5114fbf8110699c3866c7f2.pdf`（31 页 LVGL 教程）

| 引擎 | 耗时(s) | 字符数 | `SourceBlock`/Span | 抽取图片字节 | 关键特征 |
| --- | --- | --- | --- | --- | --- |
| 旧 `extractor.extract_blocks` | 0.368 | 25,566 | 374 块（含 `bbox`） | 0 | **32 个 `code` 块**（C 代码识别准确）、38 个 `title`、57 个图片占位 |
| 现 `unified_local_pymupdf` | 0.089 | 25,976 | 31 页级 Span | 0 | 纯文本 |
| WeKnora `docreader (builtin)` | 1.446 | 25,916 | **492 个 `pdf` 块** | **25 张** | 20 个 `#` 标题 + 精确坐标 + 图片字节流（无 ``` 代码围栏） |
| WeKnora `docreader (markitdown)` | 1.925 | 25,546 | 0 | 0 | 14 个 `#` 标题，无坐标无图片 |
| WeKnora `docreader (opendataloader)` | 5.468 | 25,202 | 0 | **57 张** | 39 个 `#` 标题 + Markdown 表格 + 全部 57 张图片 |

---

## 三、核心发现与 Phase 1 `docparser` 选型结论

1. **淘汰本地重型 `backend/pdfchain/`**：
   - `pdfchain` 依赖未安装的 `pdfminer.six`、`rapidocr_onnxruntime`、`rapid_table`，且本机已有官方 `WeKnora-docreader-dev` 容器开箱即用，不应再把重型 OCR/推理库塞进 API 后端虚拟环境。
2. **推荐默认生产路径：外部 WeKnora `docreader` gRPC（优先 `builtin`，复杂表格可选 `opendataloader`）**：
   - `builtin` 在 1.5–2.7s 内即可完成 5–31 页文档解析，同时给出**精确的块级 `SourceBlock(page, bbox)`** 与**图片二进制流**，可直接驱动图片资产存储、VLM 描述和前端高亮溯源；
   - `opendataloader` 的 Markdown 表格与标题层级还原最强，适合表格密集型文档（缺点是当前版本未返回 `SourceBlock` 坐标）。
3. **强化零外部依赖的本地兜底引擎（`docparser` local engine）**：
   - 当未启动 `docreader` 容器时，不能退回当前 `unified_parser` 粗糙的纯文本 `get_text("text")`，而应**把旧 `extractor.extract_blocks` 的版面块、页码/`bbox`、标题（需过滤目录点线伪标题）与 C 代码启发式识别能力吸收进 `docparser` 本地 PDF 引擎**，并把代码块用 Markdown ` ``` ` 围栏输出，同时保留页级 `SourceSpan`。
4. **移除 `markitdown` 作为 PDF 主力选项**：无图片、无定位块，表格与结构表达均弱于 `builtin` / `opendataloader`。
