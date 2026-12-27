"""docparser 统一对外入口：前置校验 + WeKnora 多引擎路由 + 输出规范化校验。"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from backend.docparser.config import ParserConfig
from backend.docparser.exceptions import InvalidDocumentError
from backend.docparser.models import ParsedDocument
from backend.docparser.normalizer import normalize_html_tables
from backend.docparser.registry import ParserEngineInfo, registry
from backend.docparser.validator import validate_and_sniff


def list_engines(
    config: ParserConfig | None = None, *, query_remote: bool = True
) -> list[ParserEngineInfo]:
    """列出全部已注册解析引擎及其可用性状态（对齐 WeKnora ListAllEngines）。"""
    cfg = config or ParserConfig()
    return registry.list_engines(cfg, query_remote=query_remote)


def parse_document(
    content: bytes,
    *,
    filename: str,
    config: ParserConfig | None = None,
) -> ParsedDocument:
    """统一内存字节解析入口：安全嗅探 → 多引擎路由 → HTML 表格规范化 → 兜底校验。"""
    cfg = config or ParserConfig()
    item = validate_and_sniff(content, filename=filename, max_file_bytes=cfg.max_file_bytes)
    doc = registry.dispatch(item, cfg)

    normalized_md = normalize_html_tables(doc.markdown)
    if normalized_md != doc.markdown:
        # 表格重写会改变全文字符长度，保守清空失效偏移以免引用错位
        doc = replace(doc, markdown=normalized_md, sources=())

    if not doc.markdown.strip() and not doc.images:
        raise InvalidDocumentError("文档解析结果为空")
    if doc.source_sha256 != item.sha256:
        doc = replace(doc, source_sha256=item.sha256)
    return doc


def parse_file(
    path: Path,
    *,
    config: ParserConfig | None = None,
) -> ParsedDocument:
    """本地文件解析入口：受限读取后委托 parse_document。"""
    cfg = config or ParserConfig()
    if not path.is_file():
        raise InvalidDocumentError(f"文件不存在: {path}")
    with path.open("rb") as fh:
        data = fh.read(cfg.max_file_bytes + 1)
    return parse_document(data, filename=path.name, config=cfg)
