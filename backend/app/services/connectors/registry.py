"""连接器适配器注册表与工厂分发（local_dir / web_crawl / s3 / notion）。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from backend.app.config import Settings
from backend.app.services.connectors.base import ConnectorProvider
from backend.app.services.connectors.local_dir import LocalDirConnector
from backend.app.services.connectors.notion import NotionConnector, NotionTransport
from backend.app.services.connectors.s3 import S3Connector, S3Transport
from backend.app.services.connectors.web_crawl import WebCrawlConnector, WebFetcher

SUPPORTED_CONNECTOR_TYPES = frozenset({"local_dir", "web_crawl", "s3", "notion"})
RESERVED_CONNECTOR_TYPES: frozenset[str] = frozenset()


class ConnectorUnsupportedError(NotImplementedError):
    """连接器类型已预留但尚未启用。"""


def validate_connector_config(
    connector_type: str,
    config: Mapping[str, Any],
    secrets: Mapping[str, Any],
    *,
    settings: Settings,
) -> dict[str, Any]:
    """校验并规范化指定类型连接器配置。"""
    ctype = str(connector_type or "").strip().lower()
    if ctype == "local_dir":
        return LocalDirConnector.validate_config(config, secrets, settings=settings)
    if ctype == "web_crawl":
        return WebCrawlConnector.validate_config(config, secrets, settings=settings)
    if ctype == "s3":
        return S3Connector.validate_config(config, secrets, settings=settings)
    if ctype == "notion":
        return NotionConnector.validate_config(config, secrets, settings=settings)
    if ctype in RESERVED_CONNECTOR_TYPES:
        raise ConnectorUnsupportedError(f"连接器类型 '{ctype}' 已预留扩展位，将在后续版本启用")
    raise ValueError(f"不支持的连接器类型: {connector_type}")


def build_connector_provider(
    connector_type: str,
    *,
    config: Mapping[str, Any],
    secrets: Mapping[str, Any],
    settings: Settings,
    web_fetcher: WebFetcher | None = None,
    s3_transport: S3Transport | None = None,
    notion_transport: NotionTransport | None = None,
    resolve_dns: bool = True,
) -> ConnectorProvider:
    """实例化只读连接器适配器。"""
    ctype = str(connector_type or "").strip().lower()
    if ctype == "local_dir":
        return LocalDirConnector(config, secrets, settings=settings)
    if ctype == "web_crawl":
        return WebCrawlConnector(
            config,
            secrets,
            settings=settings,
            fetcher=web_fetcher,
            resolve_dns=resolve_dns,
        )
    if ctype == "s3":
        return S3Connector(config, secrets, settings=settings, transport=s3_transport)
    if ctype == "notion":
        return NotionConnector(config, secrets, settings=settings, transport=notion_transport)
    if ctype in RESERVED_CONNECTOR_TYPES:
        raise ConnectorUnsupportedError(f"连接器类型 '{ctype}' 已预留扩展位，将在后续版本启用")
    raise ValueError(f"不支持的连接器类型: {connector_type}")
