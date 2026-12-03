# -*- coding: utf-8 -*-
"""统一管理项目路径与解析参数，并提供 hi_res 运行环境配置。

说明：本模块从 testdemo01 的 app/config.py 移植而来。所有解析参数与调参常量保持
不变（保证与原链路结果一致），仅将「路径解析」改为相对 langchainRag 项目、且可用
环境变量覆盖，以便集成后复用 testdemo01 已下载的模型缓存、或指定任意数据/输出目录。
"""
from __future__ import annotations

import os
from pathlib import Path

# ---- 路径解析（可用环境变量覆盖）----
_PKG_DIR = Path(__file__).resolve().parent          # backend/pdfchain
_BACKEND_DIR = _PKG_DIR.parent                       # backend
_PROJECT_ROOT = _BACKEND_DIR.parent                  # langchainRag 项目根


def _path_env(name: str, default: Path) -> Path:
    return Path(os.environ[name]) if os.environ.get(name) else default


BASE_DIR = _PROJECT_ROOT

INPUT_DIR = _path_env("PDFCHAIN_INPUT_DIR", _BACKEND_DIR / "data" / "input")
OUTPUT_DIR = _path_env("PDFCHAIN_OUTPUT_DIR", _BACKEND_DIR / "output")
PARSED_DIR = OUTPUT_DIR / "parsed"
IMAGE_DIR = OUTPUT_DIR / "images"
LOG_DIR = OUTPUT_DIR / "logs"

# ---- 解析参数 ----
PDF_STRATEGY = "hi_res"          # fast / hi_res / ocr_only
OCR_LANGUAGES = ["chi_sim"]      # OCR 语言（沿用已验证链路）
OCR_MODE = "individual_blocks"   # OCR 模式（沿用已验证链路）
INFER_TABLE_STRUCTURE = True     # 推断表格结构（生成 text_as_html）
EXTRACT_IMAGE_BLOCK_TYPES = ["Image"]  # 提取的图片元素类型

# ---- 图片后处理 ----
IMAGE_DEDUP = True                # 内容相同图片只保留一份（去重）
IMAGE_FILTER_REPEATING = True     # 过滤每页重复出现的页眉/页脚装饰图
IMAGE_REPEATING_PAGE_RATIO = 0.9  # 出现在 >= 该比例页数上视为页眉/页脚图

# ---- 页眉/页脚文本去噪（每页重复的文档标题标识、页码）----
HEADER_FOOTER_FILTER = True       # 开关：删除解析出的页眉/页脚元素
HEADER_FOOTER_TOP_RATIO = 0.12    # 页眉版带：元素底边 <= 页高 * 该值
HEADER_FOOTER_BOTTOM_RATIO = 0.90  # 页脚版带：元素顶边 >= 页高 * 该值
HEADER_FOOTER_REPEAT_RATIO = 0.5  # 同一文本出现在 >= 该比例页数上视为页眉/页脚
HEADER_FOOTER_MIN_REPEAT_PAGES = 3  # 重复判定至少需要的页数（小文档兜底）
HEADER_FOOTER_CONSECUTIVE_PAGES = 3  # 连续出现 >= 该页数也算（每章换一次的运行页眉）
HEADER_FOOTER_STRIP_CATEGORY = True  # 版带内的 Header/Footer 类型元素直接删
HEADER_FOOTER_REPORT = True       # 导出被删清单 Markdown 供人工检查

# ---- 表格后处理 ----
TABLE_POSTPROCESS = True          # 开关：目录误判修正 + 结构质量标记
TABLE_TOC_DETECT = True           # 目录/TOC 被误判为表格时重归类为 ListItem
TABLE_TOC_DOTS_THRESHOLD = 3      # 文本引导点(…/...)出现次数 >= 该值判定为目录
TABLE_TOC_LINE_THRESHOLD = 2      # 至少该数量的"…页码"结尾行才判定为目录
TABLE_QUALITY_MARK = True         # 给 text_as_html 打 table_structure_quality 标记
TABLE_EMPTY_CELL_RATIO_POOR = 0.4  # 空单元格占比 >= 该值判定结构 poor

# ---- 表格 OCR 纠正（RapidOCR / PP-OCRv3）----
TABLE_OCR = True                   # 开关：表格区域用 RapidOCR 重识别纠正中文错字
TABLE_OCR_DPI = 300                # 渲染页面裁图的分辨率
TABLE_OCR_PADDING = 0.01           # 裁剪区域相对表格宽高的外扩比例
TABLE_HTML_CORRECT = True          # 开关：用 RapidTable(SLANet) 重建 text_as_html 并纠正单元格文字
TABLE_REPORT = True                # 导出表格清单 Markdown 供人工检查

# ---- 跨页表格合并 ----
TABLE_MERGE = True                 # 开关：合并跨页表格（续表并入前页表格）
TABLE_MERGE_HEADER_ZONE_RATIO = 0.10  # 表格顶部占页高比例 <= 该值视为从页顶开始（续表特征）
TABLE_MERGE_NEAR_BOTTOM_RATIO = 0.85  # 前页表格底部占页高比例 >= 该值视为贴底被截断
TABLE_MERGE_MIN_HEADER_PAGES = 3   # 运行页眉至少出现在该数量页上才被识别并剥离

# ---- 表格续行修复（SLANet 单元格多行文本行切分误差）----
TABLE_CONTINUATION = True          # 开关：修复溢出行 + 规格续行（并回上一行）

# ---- 模型目录 ----
# 默认放 backend 下；如需复用 testdemo01 已下载的模型，用环境变量指向其目录：
#   PDFCHAIN_RAPIDOCR_MODEL_DIR=D:\Desktop\DemoProject\testdemo01\models\rapidocr
RAPIDOCR_MODEL_DIR = os.environ.get(
    "PDFCHAIN_RAPIDOCR_MODEL_DIR", str(_BACKEND_DIR / "models" / "rapidocr")
)

# ---- hi_res 运行环境（已验证可用，勿改默认值；可用环境变量覆盖以复用缓存）----
HF_ENDPOINT = os.environ.get("HF_ENDPOINT", "https://hf-mirror.com")
HF_HUB_CACHE = os.environ.get("HF_HUB_CACHE", str(_BACKEND_DIR / ".hf-cache"))
HF_HOME = os.environ.get("HF_HOME", HF_HUB_CACHE)
TESSDATA_PREFIX = os.environ.get("TESSDATA_PREFIX", str(_BACKEND_DIR / ".tessdata"))
NUMBA_CACHE_DIR = os.environ.get("NUMBA_CACHE_DIR", str(_BACKEND_DIR / ".numba-cache"))
TESSERACT_CMD = os.environ.get(
    "TESSERACT_CMD", r"C:\Program Files\Tesseract-OCR\tesseract.exe"
)


def _patch_tempfile_for_sandbox() -> None:
    """修复 Windows DSH 沙箱下 tempfile.mkdtemp 建出不可写目录的问题。

    CPython 的 mkdtemp 用 os.mkdir(name, 0o700) 建"私有"目录；在 DSH 沙箱里
    该权限生成的 DACL 会让受限进程无法写入，导致 Unstructured 的
    partition_pdf（fast 走 pdfminer 时会用 TemporaryDirectory）静默返回 0 个
    元素。这里改为用默认（继承父目录）权限建目录，其余语义不变，且仅 Windows 生效。
    """
    import os
    import random
    import string
    import tempfile

    if os.name != "nt" or getattr(tempfile, "_dsh_sandbox_patched", False):
        return

    def _mkdtemp(suffix=None, prefix=None, dir=None):
        if dir is None:
            dir = tempfile.gettempdir()
        prefix = prefix or ""
        suffix = suffix or ""
        while True:
            name = os.path.join(
                dir,
                prefix
                + "".join(random.choices(string.ascii_letters + string.digits, k=8))
                + suffix,
            )
            try:
                os.mkdir(name)  # 默认权限，沙箱可写（0o700 会失败）
                return name
            except FileExistsError:
                continue

    tempfile.mkdtemp = _mkdtemp
    tempfile._dsh_sandbox_patched = True


def load_env() -> None:
    """加载项目 .env（可选）。

    使用 python-dotenv（若已安装）；未安装时静默跳过。环境变量优先级：
    已存在的 os.environ 值不会被 .env 覆盖。
    """
    try:
        from dotenv import load_dotenv

        load_dotenv(BASE_DIR / ".env", override=False)
    except Exception:
        pass


def configure_environment() -> None:
    """配置 hi_res 解析所需的运行环境（模型缓存 / OCR / numba）。"""
    _patch_tempfile_for_sandbox()
    load_env()
    os.environ["HF_ENDPOINT"] = HF_ENDPOINT
    os.environ["HF_HUB_CACHE"] = HF_HUB_CACHE
    os.environ["HF_HOME"] = HF_HOME
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    os.environ["TESSDATA_PREFIX"] = TESSDATA_PREFIX
    os.environ["UNSTRUCTURED_DISABLE_NOTICE"] = "1"
    os.environ["PYTHONIOENCODING"] = "utf-8"
    os.environ.setdefault("NUMBA_CACHE_DIR", NUMBA_CACHE_DIR)

    try:
        import unstructured_pytesseract

        unstructured_pytesseract.pytesseract.tesseract_cmd = TESSERACT_CMD
    except Exception:
        # 缺少 tesseract 时不影响 fast 策略；hi_res 会按实际环境报错。
        pass


for directory in [INPUT_DIR, PARSED_DIR, IMAGE_DIR, LOG_DIR]:
    directory.mkdir(parents=True, exist_ok=True)
