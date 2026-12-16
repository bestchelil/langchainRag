"""连接器统一只读拉取契约与基础数据结构。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from backend.app.config import Settings


@dataclass(frozen=True)
class ConnectorItem:
    """单个外部文档条目（只读抓取产物，交由 Phase 2 统一管道校验与入库）。"""

    external_id: str
    filename: str
    content: bytes
    mime_type: str = "application/octet-stream"
    metadata: dict[str, Any] = field(default_factory=dict)
    etag: str | None = None
    last_modified: str | None = None


@dataclass
class ConnectorFetchResult:
    """单次连接器拉取结果：包含待处理条目、新游标以及 304 等未变更存活 ID 集合。"""

    items: list[ConnectorItem] = field(default_factory=list)
    new_cursor: dict[str, Any] = field(default_factory=dict)
    scanned_count: int = 0
    skipped_unchanged_ids: set[str] = field(default_factory=set)
    fetch_errors: list[dict[str, str]] = field(default_factory=list)


class ConnectorProvider(Protocol):
    """只读外部数据源适配器协议。"""

    connector_type: str

    @classmethod
    def validate_config(
        cls,
        config: Mapping[str, Any],
        secrets: Mapping[str, Any],
        *,
        settings: Settings,
    ) -> dict[str, Any]:
        """校验并规范化连接器非敏感配置。"""
        ...

    def fetch_items(self, *, cursor: Mapping[str, Any] | None = None) -> ConnectorFetchResult:
        """拉取外部数据源当前可见文档条目与增量游标。"""
        ...
