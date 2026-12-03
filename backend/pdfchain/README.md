# backend/pdfchain — testdemo01 PDF 解析链路移植

把 `D:\Desktop\DemoProject\testdemo01` 的「PDF → 统一 JSON」解析链路，以自包含子包形式
移植到 langchainRag，供项目内直接调用，且解析参数与调参常量与原链路完全一致。

## 目录结构

```
backend/pdfchain/
├── __init__.py            # 对外重导出 parse_document + 各 service + 数据模型
├── config.py              # 路径 + 解析参数 + hi_res 运行环境（与原版参数一致）
├── facade.py              # 单一入口 parse_document，复刻 testdemo01/main.py 编排
├── cli.py                 # 命令行入口 python -m backend.pdfchain.cli <pdf>
├── models/document.py     # ElementData / DocumentData
├── parser/pdf_parser.py   # validate_pdf / parse_pdf（unstructured hi_res）
├── services/              # 纯 Python 后处理 + 表格 OCR
└── utils/logger.py
```

## 调用入口

```python
from backend.pdfchain import parse_document

doc = parse_document("D:/path/to/some.pdf")           # 输出到 config.PARSED_DIR
doc = parse_document("some.pdf", output_dir="D:/out") # 指定输出目录
print(doc.file_name, doc.page_count, doc.element_count)
for el in doc.elements:
    print(el.category, el.text[:40])
```

返回 `DocumentData`（pydantic），字段：`document_id / file_name / file_path / file_size /
page_count / element_count / elements`（每个 `ElementData` 含 `category / text / page_number /
coordinates / text_as_html / image_path / metadata` 等）。

## 依赖边界（关键）

| 环节 | 依赖 | langchainRag 环境能否直接跑 |
| --- | --- | --- |
| 数据模型 + 纯 Python 后处理（serialize / header_footer_filter / image_dedup / table_postprocess / table_merge / table_continuation / table_report） | 仅标准库 + pydantic | ✅ 可直接跑 |
| `parse_pdf`（unstructured hi_res） | unstructured / unstructured-inference / tesseract / 版面模型 | ❌ 需重型环境 |
| `correct_table_text`（表格 OCR） | rapidocr_onnxruntime / rapid_table / opencv / numpy / pymupdf | ❌ 缺 cv2 等 |

`parse_pdf` 与 `correct_table_text` 均用**函数内惰性 import**：本包可被 langchainRag 正常
`import`，但调用到这两个环节时若依赖缺失会抛 `ModuleNotFoundError` 并给出提示。

## 与 langchainRag 现有抽取链的关系

langchainRag 现有 `services/extractor.py`（pypdf 纯文本 + PyMuPDF 版面 Block）走的是
「PyMuPDF 轻量自研」路线（见 `docs/02-检索架构与PDF结构化/12-PDF版面解析层技术选型文档.md` 的 A 档选型），
**不引入深度学习模型**。本包提供的是 testdemo01 的 unstructured hi_res 重路线
（OCR + 版面模型 + 表格结构 + 图片提取 + 大量后处理）。两者路线不同，未合并：本包作为
独立能力叠加，供需要「与 testdemo01 结果一致」的场景按需调用，不触碰现有 extractor 链路。

## 路径与环境变量

默认路径（相对 langchainRag 项目根，可 env 覆盖）：

| 配置 | 默认 | 覆盖 env |
| --- | --- | --- |
| 输入目录 | `backend/data/input` | `PDFCHAIN_INPUT_DIR` |
| 输出目录 | `backend/output` | `PDFCHAIN_OUTPUT_DIR` |
| RapidOCR 模型目录 | `backend/models/rapidocr` | `PDFCHAIN_RAPIDOCR_MODEL_DIR` |
| HF 缓存 | `backend/.hf-cache` | `HF_HUB_CACHE` / `HF_HOME` |
| tessdata | `backend/.tessdata` | `TESSDATA_PREFIX` |
| numba 缓存 | `backend/.numba-cache` | `NUMBA_CACHE_DIR` |
| tesseract 可执行 | `C:\Program Files\Tesseract-OCR\tesseract.exe` | `TESSERACT_CMD` |

复用 testdemo01 已下载的模型缓存时，把这些 env 指向 testdemo01 对应目录即可（例如
`HF_HUB_CACHE=D:\Desktop\DemoProject\testdemo01\.hf-cache`），避免重复下载。

## 测试

```bash
# langchainRag 环境（Python 3.11）：纯服务测试通过，test_table_ocr 因缺 cv2 自动 skip
uv run pytest tests/pdfchain -v
```
