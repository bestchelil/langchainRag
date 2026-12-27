"""WeKnora 风格多引擎注册表与路由决策（参考 engine_registry.go + docreader/parser/registry.py）。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from backend.docparser.config import ParserConfig
from backend.docparser.engines.base import ParserEngine
from backend.docparser.engines.docreader_grpc import DocReaderGrpcEngine, list_remote_engines
from backend.docparser.engines.http_remote import (
    MinerUCloudEngine,
    MinerUEngine,
    PaddleOCRVLEngine,
)
from backend.docparser.engines.office_text import (
    SIMPLE_EXTENSIONS,
    OfficeTextLocalEngine,
    SimpleFormatEngine,
)
from backend.docparser.engines.optional_local import (
    MarkItDownEngine,
    OpenDataLoaderEngine,
    markitdown_available,
    opendataloader_available,
)
from backend.docparser.engines.pdf_local import PdfLocalEngine
from backend.docparser.exceptions import RemoteParserError, UnsupportedFormatError
from backend.docparser.models import ParsedDocument
from backend.docparser.validator import ValidatedInput

_DEFAULT_ENGINE_BY_TYPE: dict[str, str] = {
    ".ppt": "markitdown",
    ".pptx": "markitdown",
}

_LOCAL_SUPPORTED_TYPES = (
    "pdf",
    "docx",
    "xlsx",
    "xlsm",
    "txt",
    "md",
    "markdown",
    "csv",
    "json",
    "html",
    "htm",
    "png",
    "jpg",
    "jpeg",
    "webp",
    "gif",
    "bmp",
    "tiff",
)

_BUILTIN_SUPPORTED_TYPES = (
    "pdf",
    "docx",
    "doc",
    "md",
    "markdown",
    "xlsx",
    "xls",
    "xlsm",
    "pptx",
    "ppt",
    "csv",
    "json",
    "epub",
    "html",
    "htm",
    "mhtml",
    "xmind",
    "jpg",
    "jpeg",
    "png",
    "gif",
    "bmp",
    "tiff",
    "webp",
)


@dataclass(frozen=True)
class ParserEngineInfo:
    """对齐 WeKnora types.ParserEngineInfo。"""

    name: str
    description: str
    file_types: tuple[str, ...]
    available: bool
    unavailable_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "file_types": list(self.file_types),
            "available": self.available,
            "unavailable_reason": self.unavailable_reason,
        }


@dataclass(frozen=True)
class EngineEntry:
    name: str
    description: str
    file_types: tuple[str, ...]
    check_available: Callable[[ParserConfig], tuple[bool, str]]
    factory: Callable[[], ParserEngine]
    is_grpc_remote: bool = False


def _has_remote_docreader(config: ParserConfig) -> bool:
    return bool(config.docreader_address.strip() and config.docreader_proto_dir.strip())


def _check_simple(_config: ParserConfig) -> tuple[bool, str]:
    return True, ""


def _check_local(_config: ParserConfig) -> tuple[bool, str]:
    return True, ""


def _check_builtin(config: ParserConfig) -> tuple[bool, str]:
    if _has_remote_docreader(config):
        return True, ""
    return False, "DocReader gRPC 服务未配置（DOCREADER_ADDRESS）"


def _check_markitdown(config: ParserConfig) -> tuple[bool, str]:
    if _has_remote_docreader(config):
        return True, ""
    return markitdown_available()


def _check_opendataloader(config: ParserConfig) -> tuple[bool, str]:
    if _has_remote_docreader(config):
        return True, ""
    return opendataloader_available()


def _check_mineru(config: ParserConfig) -> tuple[bool, str]:
    if (config.engine_overrides or {}).get("mineru_endpoint", "").strip():
        return True, ""
    return False, "MinerU 服务地址未配置（MINERU_ENDPOINT）"


def _check_mineru_cloud(config: ParserConfig) -> tuple[bool, str]:
    if (config.engine_overrides or {}).get("mineru_api_key", "").strip():
        return True, ""
    return False, "MinerU Cloud API Key 未配置（MINERU_API_KEY）"


def _check_paddleocr_vl(config: ParserConfig) -> tuple[bool, str]:
    if (config.engine_overrides or {}).get("paddleocr_vl_endpoint", "").strip():
        return True, ""
    return False, "PaddleOCR-VL 服务地址未配置（PADDLEOCR_VL_ENDPOINT）"


def _check_paddleocr_vl_cloud(config: ParserConfig) -> tuple[bool, str]:
    if (config.engine_overrides or {}).get("paddleocr_vl_cloud_token", "").strip():
        return True, ""
    return False, "PaddleOCR-VL Cloud Token 未配置（PADDLEOCR_VL_CLOUD_TOKEN）"


class _LocalCombinedEngine:
    """本地组合引擎：PDF 走 PdfLocalEngine，其他格式走 OfficeTextLocalEngine。"""

    def __init__(self) -> None:
        self._pdf = PdfLocalEngine()
        self._office = OfficeTextLocalEngine()

    def parse(self, item: ValidatedInput, config: ParserConfig) -> ParsedDocument:
        if item.resolved_ext() == ".pdf":
            return self._pdf.parse(item, config)
        return self._office.parse(item, config)


class ParserEngineRegistry:
    """参考 WeKnora engine_registry.go 的多引擎注册与路由中心。"""

    def __init__(self) -> None:
        self._entries: dict[str, EngineEntry] = {}
        self._order: list[str] = []

    def register(self, entry: EngineEntry) -> None:
        if entry.name not in self._entries:
            self._order.append(entry.name)
        self._entries[entry.name] = entry

    def get(self, name: str) -> EngineEntry | None:
        return self._entries.get(name)

    def resolve_engine_name(self, ext: str, config: ParserConfig) -> str:
        """参照 WeKnora ChunkingConfig.ResolveParserEngine + NewReader 决策最终引擎名。"""
        norm_ext = ext.lower() if ext.startswith(".") else f".{ext.lower()}"
        explicit = (config.engine or "").strip().lower()
        if explicit and explicit != "auto":
            return explicit

        bare_ext = norm_ext.lstrip(".")
        for rule in config.parser_engine_rules:
            rule_types = {ft.lower().lstrip(".") for ft in rule.file_types}
            if bare_ext in rule_types and rule.engine.strip():
                return rule.engine.strip().lower()

        has_remote = _has_remote_docreader(config)
        if has_remote:
            if norm_ext in SIMPLE_EXTENSIONS:
                return "simple"
            if norm_ext in _DEFAULT_ENGINE_BY_TYPE:
                return _DEFAULT_ENGINE_BY_TYPE[norm_ext]
            return "builtin"

        if norm_ext in _DEFAULT_ENGINE_BY_TYPE:
            preferred = _DEFAULT_ENGINE_BY_TYPE[norm_ext]
            entry = self._entries.get(preferred)
            if entry is not None:
                ok, _ = entry.check_available(config)
                if ok:
                    return preferred
        return "local"

    def dispatch(self, item: ValidatedInput, config: ParserConfig) -> ParsedDocument:
        """解析路由主入口：选定引擎 -> 调用解析 -> 必要时按 allow_local_fallback 回退。"""
        chosen = self.resolve_engine_name(item.resolved_ext(), config)
        entry = self._entries.get(chosen)
        if entry is None:
            if _has_remote_docreader(config):
                return self._run_grpc_with_fallback(item, config, remote_engine=chosen)
            raise UnsupportedFormatError(f"未知的解析引擎: {chosen}")

        use_grpc = entry.is_grpc_remote or (
            chosen in {"markitdown", "opendataloader"} and _has_remote_docreader(config)
        )
        if use_grpc:
            return self._run_grpc_with_fallback(item, config, remote_engine=chosen)

        ok, reason = entry.check_available(config)
        if not ok:
            if chosen in {"mineru", "mineru_cloud", "paddleocr_vl", "paddleocr_vl_cloud"}:
                raise RemoteParserError(f"解析引擎 {chosen} 不可用: {reason}")
            raise UnsupportedFormatError(f"解析引擎 {chosen} 不可用: {reason}")
        return entry.factory().parse(item, config)

    def _run_grpc_with_fallback(
        self, item: ValidatedInput, config: ParserConfig, *, remote_engine: str
    ) -> ParsedDocument:
        grpc_engine = DocReaderGrpcEngine()
        try:
            return grpc_engine.parse(item, config, remote_engine_override=remote_engine)
        except RemoteParserError:
            if not config.allow_local_fallback:
                raise
            return _LocalCombinedEngine().parse(item, config)

    def list_engines(
        self, config: ParserConfig, *, query_remote: bool = True
    ) -> list[ParserEngineInfo]:
        """合并本地注册引擎与远程 DocReader ListEngines（对齐 WeKnora ListAllEngines）。"""
        has_remote = _has_remote_docreader(config)
        remote_map: dict[str, dict[str, Any]] = {}
        if query_remote and has_remote:
            try:
                for info in list_remote_engines(config):
                    remote_map[str(info["name"])] = info
            except RemoteParserError:
                remote_map = {}

        seen: set[str] = set()
        out: list[ParserEngineInfo] = []
        for name in self._order:
            entry = self._entries[name]
            seen.add(name)
            file_types = entry.file_types
            desc = entry.description
            if name in remote_map:
                rm = remote_map[name]
                if rm.get("file_types"):
                    file_types = tuple(str(x) for x in rm["file_types"])
                if rm.get("description"):
                    desc = str(rm["description"])
            available, reason = entry.check_available(config)
            if name in remote_map and not remote_map[name].get("available", True):
                # 仅当无本地可用替代时才标为不可用
                if entry.is_grpc_remote or not available:
                    available = False
                    reason = str(remote_map[name].get("unavailable_reason") or reason)
            out.append(
                ParserEngineInfo(
                    name=name,
                    description=desc,
                    file_types=file_types,
                    available=available,
                    unavailable_reason=reason,
                )
            )

        for rname, rm in remote_map.items():
            if rname in seen:
                continue
            out.append(
                ParserEngineInfo(
                    name=rname,
                    description=str(rm.get("description") or ""),
                    file_types=tuple(str(x) for x in (rm.get("file_types") or ())),
                    available=bool(rm.get("available", True)),
                    unavailable_reason=str(rm.get("unavailable_reason") or ""),
                )
            )
        return out


def build_default_registry() -> ParserEngineRegistry:
    reg = ParserEngineRegistry()
    reg.register(
        EngineEntry(
            name="builtin",
            description="DocReader gRPC 流式解析引擎（支持逐页 PDF 路由与多格式转换）",
            file_types=_BUILTIN_SUPPORTED_TYPES,
            check_available=_check_builtin,
            factory=DocReaderGrpcEngine,
            is_grpc_remote=True,
        )
    )
    reg.register(
        EngineEntry(
            name="simple",
            description="轻量内建文本/CSV/JSON/图片解析引擎（零外部依赖）",
            file_types=tuple(sorted(e.lstrip(".") for e in SIMPLE_EXTENSIONS)),
            check_available=_check_simple,
            factory=SimpleFormatEngine,
        )
    )
    reg.register(
        EngineEntry(
            name="local",
            description="本地组合解析引擎（PyMuPDF 逐页 PDF + Office/文本）",
            file_types=_LOCAL_SUPPORTED_TYPES,
            check_available=_check_local,
            factory=_LocalCombinedEngine,
        )
    )
    reg.register(
        EngineEntry(
            name="markitdown",
            description="MarkItDown 解析引擎（Office/PPT/CSV/PDF）",
            file_types=(
                "md", "markdown", "pdf", "docx", "doc",
                "pptx", "ppt", "xlsx", "xls", "csv",
            ),
            check_available=_check_markitdown,
            factory=MarkItDownEngine,
        )
    )
    reg.register(
        EngineEntry(
            name="opendataloader",
            description="OpenDataLoader PDF 版面解析引擎（需 Java 11+）",
            file_types=("pdf",),
            check_available=_check_opendataloader,
            factory=OpenDataLoaderEngine,
        )
    )
    reg.register(
        EngineEntry(
            name="mineru",
            description="自建 MinerU 文档解析服务",
            file_types=(
                "pdf", "jpg", "jpeg", "png", "bmp", "tiff",
                "doc", "docx", "ppt", "pptx", "xlsx",
            ),
            check_available=_check_mineru,
            factory=MinerUEngine,
        )
    )
    reg.register(
        EngineEntry(
            name="mineru_cloud",
            description="MinerU Cloud API",
            file_types=("pdf", "jpg", "jpeg", "png", "bmp", "tiff", "doc", "docx", "ppt", "pptx"),
            check_available=_check_mineru_cloud,
            factory=MinerUCloudEngine,
        )
    )
    reg.register(
        EngineEntry(
            name="paddleocr_vl",
            description="自建 PaddleOCR-VL 版面解析服务",
            file_types=("pdf", "jpg", "jpeg", "png", "bmp", "tiff"),
            check_available=_check_paddleocr_vl,
            factory=lambda: PaddleOCRVLEngine(cloud=False),
        )
    )
    reg.register(
        EngineEntry(
            name="paddleocr_vl_cloud",
            description="PaddleOCR-VL AI Studio 云端 API",
            file_types=("pdf", "jpg", "jpeg", "png", "bmp", "tiff"),
            check_available=_check_paddleocr_vl_cloud,
            factory=lambda: PaddleOCRVLEngine(cloud=True),
        )
    )
    return reg


registry = build_default_registry()
