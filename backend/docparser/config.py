"""docparser 纯数据配置（不读取环境变量或 Settings 单例）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

EngineType = Literal["auto", "local", "builtin", "opendataloader"]


@dataclass(frozen=True)
class ParserConfig:
    """解析器运行配置。

    Attributes:
        engine: 解析引擎类型，``"auto"`` 表示自动探测。
        max_file_bytes: 单文件大小上限（字节），默认 20 MiB。
        layout_grouping_enabled: 是否启用本地 PDF 版面增强。
        layout_max_chars: 版面分组的最大字符数。
        extract_pdf_images: 是否提取 PDF 内嵌图片。
        docreader_address: 外部 WeKnora docreader 的 gRPC 地址。
        docreader_proto_dir: docreader 的 proto 文件目录。
        docreader_tls: 连接 docreader 是否启用 TLS。
        docreader_auth_token: 连接 docreader 的鉴权 token。
        docreader_timeout: 请求超时时间（秒）。
        allow_local_fallback: docreader 不可用时是否允许回退本地解析。
    """

    engine: EngineType = "auto"
    max_file_bytes: int = 20 * 1024 * 1024
    # 本地 PDF 版面增强开关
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
