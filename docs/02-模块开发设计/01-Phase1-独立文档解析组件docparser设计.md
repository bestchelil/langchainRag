# Phase 1 模块开发设计文档：独立文档解析组件（`docparser`）

> **状态**：设计待确认（编码前文档）  
> **所属阶段**：Phase 1  
> **目标路径**：`backend/docparser/`

---

## 1. 模块目标与职责

### 1.1 模块目标
将原散落在旧 `extractor.py`、`layout_grouping.py`、`documents_service.py`（魔数嗅探）、`weknora_reader.py`、`weknora_grpc.py` 以及 `ingestion/unified_parser.py` 中的文档识别与格式解析能力，抽离并重构为一个**完全独立、无业务状态、零框架耦合**的文档解析组件 `backend/docparser/`，为新多知识库平台的入库流水线提供统一的解析入口。

### 1.2 核心职责
1. **统一输入校验与安全嗅探**：校验文件名合法性、字节非空、大小上限，并执行基于文件魔数/内部结构的真实类型嗅探，拒绝伪装扩展名或二进制垃圾文件。
2. **多引擎统一路由与抽象**：通过标准 `BaseDocumentParser` 协议整合两类底层能力：
   - **外部 WeKnora `docreader` gRPC 引擎**（主力推荐，支持 `builtin`、`opendataloader` 及按需降级，结合本机实测优先 `builtin` 或表格场景 `opendataloader`）；
   - **本地零外部依赖解析引擎**（融合旧 `extractor.extract_blocks` + `layout_grouping` 强化 PDF 版面/标题/代码块与页内图片提取，并支持 DOCX/XLSX/MD/TXT/HTML/图片）。
3. **统一结构化输出契约**：向调用方返回一致的 `ParsedDocument`（含标准 Markdown、`ParsedBlock` 结构化块流、`SourceSpan` 精确字符区间定位、`ParsedImage` 图片字节与引用、文档 SHA-256 及元数据）。

### 1.3 严格解耦边界（严禁依赖清单）
`backend/docparser/` **不得导入或依赖**以下任何上层模块：
- `backend.db.*`（SQLAlchemy ORM / Session）
- `backend.app.config`（`Settings` 单例，配置必须由调用方通过 `ParserConfig` 注入）
- `fastapi` / `celery` / `pymilvus` / `langchain`

---

## 2. 功能需求及边界

### 2.1 支持格式清单（In Scope）

| 类别 | 扩展名 | 本地引擎实现 | 外部 WeKnora `docreader` |
| --- | --- | --- | --- |
| 纯文本 / Markdown | `.txt`, `.md`, `.markdown` | UTF-8 解码 + 标题提取 | 支持 |
| PDF | `.pdf` | PyMuPDF 版面块 + 标题/代码启发式 + 可选 `layout_grouping` + 图片抽取 | `builtin`（带坐标/图片）/ `opendataloader`（强表格） |
| Word | `.docx` | `python-docx` 段落 + 标题样式 + 表格转 Markdown | 支持 |
| Excel | `.xlsx`, `.xlsm` | `openpyxl`（需补入 `pyproject.toml`）多 Sheet 转 Markdown 表格 | 支持 |
| 网页 | `.html`, `.htm` | HTML 标签清洗与块级换行提取 | 支持 |
| 图片 | `.png`, `.jpg`, `.jpeg`, `.webp` | 封装为 `ParsedImage` + Markdown 图片占位 | 支持（可配合方向/OCR 预处理） |

### 2.2 本阶段边界（Out of Scope）
- **不做切分（Chunking）**：父子切分由上层 `chunker.py` 消费 `ParsedDocument.markdown` 与 `sources` 完成。
- **不做磁盘持久化与 DB 写入**：图片落盘、URL 重写及 `KnowledgeSource`/`KnowledgeChunk` 落库仍由 `ingestion/pipeline.py` 负责。
- **不直接调用 VLM / LLM / Embedding**：图像描述（VLM Caption）属于后置富化阶段，由 `ingestion/pipeline.py` 基于 `ParsedDocument.images` 调用。
- **不支持已淘汰的 `backend/pdfchain/`（`unstructured hi_res`）**：依据 Phase 0 实测结论，复杂版面与 OCR 统一交由独立部署的 WeKnora `docreader` 承担。
- **不支持老旧二进制 `.doc`**：`docparser` 本地引擎对其显式返回不支持错误（若配置了外部 `docreader` 可交由其尝试处理）。

---

## 3. 整体实现思路

1. **协议先行的适配器架构（Strategy / Adapter Pattern）**：
   - 定义 `DocumentParserBackend` 抽象协议和纯数据配置 `ParserConfig`。
   - **路由策略**：
     - `engine="local"` → 强制走本地解析器集合（`LocalParserRegistry`）；
     - `engine in {"builtin", "opendataloader"}` 且已配置 `docreader_address` + `docreader_proto_dir` → 走 `DocReaderGrpcParser`；
     - `engine="auto"`（默认）：若配置了 `docreader_address` 则优先尝试 `DocReaderGrpcParser(builtin)`；若未配置则自动走 `LocalParserRegistry`。关于故障回退：配置了 `auto_fallback_to_local=True` 时可在 gRPC 不可达时透明回退本地，生产显式指定远程引擎时失败即上抛 `RemoteParserError`（避免静默降级掩盖服务故障）。
2. **用旧系统的精华重构本地 PDF 解析（消除 Phase 0 发现的退化）**：
   - Phase 0 实测表明，当前 `unified_parser._parse_pdf_local` 丢掉了旧 `extractor.py` 的全部版面启发式。
   - 新 `docparser/parsers/pdf_local.py` 将吸收旧 `extractor.extract_blocks` + `layout_grouping.group_blocks`，并做三项关键增强：
     1. **过滤目录点线伪标题**：标题正则排除包含连续点线（如 `1.1 .... 3`）的目录项，避免错误切分章节；
     2. **输出结构化 Markdown 映射**：`title` → `#` / `##` / `###` 标题，`code` → ` ``` ` 代码围栏，`text` → 正文段落，`image` → 提取页面内嵌图片字节并生成 `![img](local://...)` 引用，让 `chunk_parent_child_spans` 能真正激活保护范围与标题面包屑；
     3. **精确字符偏移反算**：在拼接最终 `markdown` 时，同步为每个输出块记录精确 `[start, end)` `SourceSpan`（含 `type="pdf"`、`page`、`bbox`、`block_type`）与 `ParsedBlock`。
3. **统一前置安全网（Magic Sniffing）**：
   - 将原 `documents_service._sniff_real_type` 抽入 `docparser/validator.py`，在解析任何字节前完成文件名清理、空字节拦截、大小校验与魔数/ZIP 结构校验（`.pdf` 校验 `%PDF-`；`.docx`/`.xlsx` 校验 `PK\x03\x04` 及对应 OOXML 内部清单；图片校验文件头；纯文本校验 UTF-8 增量解码且无 `\x00`）。
4. **向后兼容的平替与旧文件收口**：
   - 保留 `ParsedDocument`、`SourceSpan`、`ParsedImage` 字段名与 `ingestion/pipeline.py` 完全兼容，并新增 `blocks: tuple[ParsedBlock, ...]`（默认空元组）作为结构化块扩展字段。
   - Phase 1 完成后，将移除 `services/extractor.py`、`services/layout_grouping.py`、`services/weknora_reader.py`、`services/weknora_grpc.py` 及 `services/ingestion/unified_parser.py`，全工程统一依赖 `backend.docparser`。

---

## 4. 核心执行流程

```mermaid
flowchart TD
    A["调用 parse_document(content, filename, config)"] --> B["1. validator.validate_and_sniff()"]
    B -->|文件名非法/超限/魔数不符| E1["抛出 InvalidDocumentError / UnsupportedFormatError"]
    B -->|校验通过, 计算 sha256| C{"2. 选择解析后端\n(engine / docreader 配置)"}
    C -->|走外部 gRPC| D1["DocReaderGrpcParser\nReadStream → decode_read_stream"]
    D1 -->|网络/流畸形/超时| E2{"allow_local_fallback?"}
    E2 -- "False" --> E3["抛出 RemoteParserError"]
    E2 -- "True" --> D2
    C -->|走本地引擎| D2["LocalParserRegistry 按扩展名分发"]
    D2 -->|.pdf| P1["pdf_local: PyMuPDF 版面抽取\n→ 过滤目录伪标题 → grouping\n→ 渲染 Markdown + 图片 + Blocks + Spans"]
    D2 -->|.docx/.xlsx/.html/.md/.txt/img| P2["对应本地格式解析器"]
    D1 --> F["3. 后置规范化校验\n(markdown 非空或 images 非空 / span 越界检查)"]
    P1 --> F
    P2 --> F
    F --> G["返回 ParsedDocument(markdown, blocks, sources, images, metadata, source_sha256)"]
```

---

## 5. 数据结构与接口契约设计

> 注：`docparser` 本身不拥有任何数据库表；本节定义其核心内存数据契约，以及与上游 `KnowledgeSource` / `KnowledgeChunk` 的映射规则。

### 5.1 核心内存数据模型（`backend/docparser/models.py`）

```python
@dataclass(frozen=True)
class SourceSpan:
    """Markdown 中一段字符区间与原文档位置的映射。"""
    start: int                 # Unicode 字符起始偏移（含）
    end: int                   # Unicode 字符结束偏移（不含）
    locator_json: str          # JSON: {"type": "pdf", "page": 1, "bbox": [x0,y0,x1,y1], "block_type": "text"}

@dataclass(frozen=True)
class ParsedBlock:
    """统一版面/结构块（供切分与调试保留块级结构）。"""
    block_type: Literal["text", "title", "code", "table", "image"]
    content: str
    page: int | None = None
    bbox: tuple[float, float, float, float] | None = None
    heading_level: int | None = None
    start: int = 0
    end: int = 0

@dataclass(frozen=True)
class ParsedImage:
    """抽取出的图片资产（内存字节流，不写磁盘）。"""
    filename: str
    original_ref: str          # Markdown 中原始引用路径，供上层重写为资产 URL
    mime_type: str
    storage_key: str
    data: bytes

@dataclass(frozen=True)
class ParsedDocument:
    """docparser 唯一对外标准产物。"""
    markdown: str
    metadata: dict[str, str]
    sources: tuple[SourceSpan, ...]
    images: tuple[ParsedImage, ...]
    blocks: tuple[ParsedBlock, ...] = ()
    source_sha256: str | None = None
```

### 5.2 配置契约（`backend/docparser/config.py`）

```python
@dataclass(frozen=True)
class ParserConfig:
    engine: Literal["auto", "local", "builtin", "opendataloader"] = "auto"
    max_file_bytes: int = 20 * 1024 * 1024
    # 本地 PDF 版面配置
    layout_grouping_enabled: bool = True
    layout_max_chars: int = 1200
    extract_pdf_images: bool = True
    # 外部 WeKnora docreader gRPC 配置
    docreader_address: str = ""
    docreader_proto_dir: str = ""
    docreader_tls: bool = False
    docreader_auth_token: str = ""
    docreader_timeout: float = 1800.0
    allow_local_fallback: bool = False
```

### 5.3 与上层数据库模型的映射边界
- `ParsedDocument.source_sha256` → 写入 `KnowledgeSource.source_sha256`（KB 内唯一去重）；
- `ParsedDocument.images` → `ingestion/pipeline.py` 写入 `{kb_asset_dir}/{kb_id}/{source_id}/`，并调用 `rewrite_images_and_remap_spans` 更新 `markdown` 和 `sources`；
- `ParsedDocument.markdown` + `sources` → 经 `chunker.chunk_parent_child_spans` 写入 `KnowledgeChunk`（`locators` 保留 `page`、`bbox`、`heading`、`context_header`）。

---

## 6. 核心类、函数及目录结构设计

### 6.1 包目录结构

```text
backend/docparser/
├── __init__.py              # 对外暴露 parse_document, ParserConfig, ParsedDocument 及异常类
├── models.py                # SourceSpan, ParsedBlock, ParsedImage, ParsedDocument
├── config.py                # ParserConfig（纯 dataclass，无 pydantic-settings 依赖）
├── exceptions.py            # DocParserError, UnsupportedFormatError, InvalidDocumentError, RemoteParserError
├── validator.py             # 文件名合法性检查、字节大小校验、魔数与结构嗅探、SHA-256 计算
├── facade.py                # parse_document() / parse_file() 主入口与引擎调度
└── engines/
    ├── __init__.py
    ├── base.py              # ParserEngine Protocol
    ├── docreader_grpc.py    # WeKnora docreader gRPC 传输与 ReadStream 解码、PreprocessImage
    ├── pdf_local.py         # PyMuPDF 版面块 + 启发式标题/代码 + layout_grouping + 图片抽取 + Markdown 渲染
    └── office_text.py       # TXT / MD / DOCX / XLSX / HTML / Image 本地解析实现
```

### 6.2 核心对外接口签名

```python
def parse_document(
    content: bytes,
    *,
    filename: str,
    config: ParserConfig | None = None,
) -> ParsedDocument:
    """统一内存字节解析入口：校验嗅探 → 引擎路由 → 规范化输出。"""

def parse_file(
    path: Path,
    *,
    config: ParserConfig | None = None,
) -> ParsedDocument:
    """本地文件便捷解析入口：流式受限读取后委托 parse_document。"""
```

---

## 7. 与其他模块的交互方式

1. **与配置模块交互**：在 `backend/app/services/ingestion/pipeline.py`（或小适配器函数 `build_parser_config(settings)`）中把 `Settings` 转换为 `docparser.ParserConfig`，不把 `Settings` 传进 `docparser` 内部。
2. **与入库流水线交互**：
   - `knowledge_bases.py` 上传校验优先复用 `docparser.validator`（或直接捕获 `docparser` 异常映射为 HTTP `400`/`413`/`502`）；
   - `ingestion/pipeline.py` 将 `from backend.app.services.ingestion.unified_parser import parse_document_bytes` 替换为 `from backend.docparser import parse_document`。
3. **与前端交互**：
   - `DocumentListView.vue` 的引擎下拉选项与 `ParserConfig.engine` 保持一致（`auto` / `builtin` / `opendataloader` / `local`）。

---

## 8. 异常处理与边界情况

| 异常类 | 触发场景 | 上层建议 HTTP 映射 |
| --- | --- | --- |
| `InvalidDocumentError` | 文件名为空/含路径分隔符/超长、字节为空、超 `max_file_bytes`、魔数或 ZIP 结构不匹配、UTF-8 解码失败或含 `\x00` | `400`（超限单独 `413`） |
| `UnsupportedFormatError` | 扩展名不在支持白名单（含 `.doc` 本地不支持）、PDF 为纯扫描件且未开外部 OCR | `400` |
| `RemoteParserError` | gRPC 地址/proto 未配置、TLS/Token 参数非法、连接失败、流帧顺序错误、超限、服务端返回 `error` | `502`（未配置可 `503`） |

关键边界防护：
- **ZIP Bomb / 伪装文件防护**：对 `.docx`/`.xlsx` 使用 `zipfile.ZipFile` 验证内部必须存在 `[Content_Types].xml`（及 `.xlsx` 的 `xl/` 目录），避免改名 zip/exe 绕过。
- **跨平台流限制**：沿用并保留 `decode_read_stream` 对 `max_image_count`、`max_image_bytes`、`max_markdown_bytes`、`max_source_blocks` 等内存上限，防止恶意大包 OOM。
- **纯图片扫描件 PDF**：本地 `pdf_local` 抽取字符为空时，若已提取出页面图片或开启外部 `docreader` 应给出明确区分提示；纯文本兜底也为空则稳定抛出 `UnsupportedFormatError("PDF contains no extractable text")`。
- **PyMuPDF 弃用告警消除**：统一使用 `import pymupdf` 替代 `import fitz`，消除 Phase 0 观察到的 `FutureWarning`。

---

## 9. 测试方案及验收标准

### 9.1 单元测试（`tests/test_docparser.py`，零外部依赖）
1. **安全校验测试**：测试空文件名、路径穿越 `../a.pdf`、伪装 `.pdf`（非 `%PDF-` 开头）、损坏 `.docx`、含 `\x00` 的 `.txt`、超大小文件均准确抛 `InvalidDocumentError` / `UnsupportedFormatError`。
2. **多格式本地解析测试**：动态构造真实内存样本测试 `.txt`、`.md`、`.html`（含 `<script>` 剥离）、`.docx`（含段落+表格转 Markdown）、`.xlsx`（含多 Sheet 转 Markdown 表格）、`.png`（图片字节与 `original_ref`）。
3. **本地 PDF 版面增强测试**：用 `pymupdf` 现场生成含标题（含目录点线干扰）、C 代码块（等宽字体/语法特征）及内嵌图片的测试 PDF，验证输出 Markdown 正确生成 `#` 标题、过滤目录伪标题、包裹 ` ``` ` 代码块，且每个 `SourceSpan` 的 `[start:end]` 与 `markdown` 严格对齐。
4. **gRPC 协议与流解码测试**：使用 Fake `StreamFrame` 序列验证 `decode_read_stream` 正常路径与各类畸形流拦截（重复 `meta`、图片先于 `meta`、越界 `SourceBlock`、超限截断、token 无 TLS 拦截）。
5. **独立性断言**：测试验证导入 `backend.docparser` 时不会触发导入 `sqlalchemy`、`fastapi`、`celery`、`pymilvus` 或加载 `.env`。

### 9.2 集成验收测试（可选对接本机 `WeKnora-docreader-dev`）
- 编写可跳过标记的集成测试（当 `127.0.0.1:50051` 可达时执行），验证 `ParserConfig(engine="builtin")` 与 `ParserConfig(engine="opendataloader")` 通过真实 `docreader` 解析样本 PDF 并完成 `ingestion/pipeline.py` 端到端入库。
- 门禁通过标准：`pytest`、`ruff check .`、`pyrefly check` 全部零错误。

---

## 10. 后续扩展方向

1. **扫描件 OCR / VLM 页面理解扩展**：当检测到 PDF 页面仅含整页大图无文本层时，在 `docparser` 内部或上层接入页面级 VLM / `docreader` OCR 策略。
2. **独立 PyPI 子包化**：由于 `backend/docparser/` 零耦合业务层，后续如需拆分为独立微服务或被外部脚本复用，可直接抽出为独立 Python package。
3. **更多企业格式扩展**：按需在 `engines/office_text.py` 增加 `.pptx`、`.csv`、`.epub` 支持，或在配置中开放 `docreader` 更多引擎参数。
