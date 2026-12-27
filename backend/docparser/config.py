"""docparser 纯数据配置（不读取环境变量或 Settings 单例）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

EngineType = Literal[
    "auto",
    "local",
    "simple",
    "builtin",
    "markitdown",
    "opendataloader",
    "mineru",
    "mineru_cloud",
    "paddleocr_vl",
    "paddleocr_vl_cloud",
]


@dataclass(frozen=True)
class ParserEngineRule:
    """按文件扩展名映射到指定解析引擎（参考 WeKnora types.ParserEngineRule）。"""

    file_types: tuple[str, ...]
    engine: str


@dataclass(frozen=True)
class ParserConfig:
    """解析器运行配置。"""

    engine: EngineType = "auto"
    max_file_bytes: int = 50 * 1024 * 1024
    # 本地 PDF 版面增强与逐页路由配置
    layout_grouping_enabled: bool = True
    layout_max_chars: int = 1200
    extract_pdf_images: bool = True
    pdf_force_scanned: bool = False
    pdf_render_dpi: int = 200
    pdf_jpeg_quality: int = 85
    # 外部 WeKnora / Python docreader gRPC 配置
    docreader_address: str = ""
    docreader_proto_dir: str = ""
    docreader_tls: bool = False
    docreader_auth_token: str = ""
    docreader_timeout: float = 1800.0
    allow_local_fallback: bool = False
    # WeKnora 风格多引擎规则与引擎参数覆盖（endpoint / api_key 等）
    parser_engine_rules: tuple[ParserEngineRule, ...] = ()
    engine_overrides: dict[str, str] = field(default_factory=dict)
