"""Notion 协同文档只读连接器：last_edited_time 增量游标与 Block 树转 Markdown。"""

from __future__ import annotations

import json
import re
import urllib.request
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Protocol

from backend.app.config import Settings
from backend.app.services.connectors.base import ConnectorFetchResult, ConnectorItem

_NOTION_API_BASE = "https://api.notion.com/v1"
_NOTION_VERSION = "2022-06-28"


class NotionTransport(Protocol):
    """可注入 Notion API 传输协议（单测可完全离线 Mock）。"""

    def search_pages(self, *, start_cursor: str | None = None) -> dict[str, Any]: ...

    def query_database(
        self, *, database_id: str, start_cursor: str | None = None
    ) -> dict[str, Any]: ...

    def get_page(self, *, page_id: str) -> dict[str, Any]: ...

    def get_block_children(
        self, *, block_id: str, start_cursor: str | None = None
    ) -> dict[str, Any]: ...


class UrllibNotionTransport:
    """基于标准库 urllib 的 Notion REST API 只读客户端。"""

    def __init__(self, *, token: str, timeout_sec: int = 15) -> None:
        self.token = token
        self.timeout_sec = timeout_sec

    def _call(
        self, path: str, *, method: str = "GET", body: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        url = f"{_NOTION_API_BASE}{path}"
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Notion-Version": _NOTION_VERSION,
            "Content-Type": "application/json",
        }
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
            return dict(json.loads(resp.read().decode("utf-8")))

    def search_pages(self, *, start_cursor: str | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {"filter": {"value": "page", "property": "object"}}
        if start_cursor:
            payload["start_cursor"] = start_cursor
        return self._call("/search", method="POST", body=payload)

    def query_database(
        self, *, database_id: str, start_cursor: str | None = None
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if start_cursor:
            payload["start_cursor"] = start_cursor
        return self._call(f"/databases/{database_id}/query", method="POST", body=payload)

    def get_page(self, *, page_id: str) -> dict[str, Any]:
        return self._call(f"/pages/{page_id}", method="GET")

    def get_block_children(
        self, *, block_id: str, start_cursor: str | None = None
    ) -> dict[str, Any]:
        qs = f"?start_cursor={start_cursor}" if start_cursor else ""
        return self._call(f"/blocks/{block_id}/children{qs}", method="GET")


def _rich_text_to_str(rich_list: Any) -> str:
    if not isinstance(rich_list, list):
        return ""
    parts: list[str] = []
    for item in rich_list:
        if isinstance(item, Mapping):
            parts.append(str(item.get("plain_text") or ""))
    return "".join(parts)


def _extract_page_title(page: Mapping[str, Any]) -> str:
    props = page.get("properties")
    if isinstance(props, Mapping):
        for prop in props.values():
            if isinstance(prop, Mapping) and prop.get("type") == "title":
                title = _rich_text_to_str(prop.get("title"))
                if title.strip():
                    return title.strip()
    return str(page.get("id") or "notion_page")


def _safe_md_filename(title: str, page_id: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n]+', "_", title).strip(" .")
    if not cleaned:
        cleaned = page_id[:16]
    if len(cleaned) > 100:
        cleaned = cleaned[:100]
    return f"{cleaned}.md"


def blocks_to_markdown(blocks: list[dict[str, Any]], *, indent: int = 0) -> str:
    """将 Notion Block 树确定性渲染为结构化 Markdown。"""
    lines: list[str] = []
    prefix = "  " * indent
    for blk in blocks:
        btype = str(blk.get("type") or "")
        data = blk.get(btype) if isinstance(blk.get(btype), Mapping) else {}
        text = _rich_text_to_str(data.get("rich_text") if isinstance(data, Mapping) else [])

        if btype == "heading_1":
            lines.append(f"# {text}")
        elif btype == "heading_2":
            lines.append(f"## {text}")
        elif btype == "heading_3":
            lines.append(f"### {text}")
        elif btype == "bulleted_list_item":
            lines.append(f"{prefix}- {text}")
        elif btype == "numbered_list_item":
            lines.append(f"{prefix}1. {text}")
        elif btype == "to_do":
            checked = bool(data.get("checked")) if isinstance(data, Mapping) else False
            mark = "x" if checked else " "
            lines.append(f"{prefix}- [{mark}] {text}")
        elif btype == "quote":
            lines.append(f"> {text}")
        elif btype == "callout":
            lines.append(f"> {text}")
        elif btype == "code":
            lang = str(data.get("language") or "") if isinstance(data, Mapping) else ""
            lines.append(f"```{lang}\n{text}\n```")
        elif btype == "divider":
            lines.append("---")
        elif text:
            lines.append(f"{prefix}{text}")

        children = blk.get("_children")
        if isinstance(children, list) and children:
            child_md = blocks_to_markdown(children, indent=indent + 1)
            if child_md:
                lines.append(child_md)
    return "\n\n".join(line for line in lines if line.strip())


class NotionConnector:
    """Notion 只读增量同步连接器。"""

    connector_type = "notion"

    def __init__(
        self,
        config: Mapping[str, Any],
        secrets: Mapping[str, Any] | None = None,
        *,
        settings: Settings,
        transport: NotionTransport | None = None,
    ) -> None:
        self.settings = settings
        self.secrets = dict(secrets or {})
        self.config = self.validate_config(config, self.secrets, settings=settings)
        self.transport = transport or UrllibNotionTransport(
            token=str(self.secrets.get("integration_token") or "")
        )

    @classmethod
    def validate_config(
        cls,
        config: Mapping[str, Any],
        secrets: Mapping[str, Any],
        *,
        settings: Settings,
    ) -> dict[str, Any]:
        del secrets
        raw_dbs = config.get("database_ids") or []
        raw_pages = config.get("page_ids") or []
        if not isinstance(raw_dbs, list) or not isinstance(raw_pages, list):
            raise ValueError("database_ids 与 page_ids 必须是字符串列表")
        database_ids = [str(x).strip() for x in raw_dbs if str(x or "").strip()]
        page_ids = [str(x).strip() for x in raw_pages if str(x or "").strip()]

        max_cap = int(getattr(settings, "connector_max_items_per_sync", 200))
        max_pages = int(config.get("max_pages", min(100, max_cap)))
        max_depth = int(config.get("max_block_depth", 3))
        if max_pages < 1 or max_pages > max_cap:
            raise ValueError(f"max_pages 必须在 1 到 {max_cap} 之间")
        if max_depth < 1 or max_depth > 5:
            raise ValueError("max_block_depth 必须在 1 到 5 之间")
        return {
            "database_ids": database_ids,
            "page_ids": page_ids,
            "max_pages": max_pages,
            "max_block_depth": max_depth,
        }

    def _collect_pages(self) -> list[dict[str, Any]]:
        max_pages = int(self.config["max_pages"])
        collected: list[dict[str, Any]] = []
        seen_ids: set[str] = set()

        def _add_page(p: dict[str, Any]) -> None:
            pid = str(p.get("id") or "").strip()
            if pid and pid not in seen_ids and len(collected) < max_pages:
                seen_ids.add(pid)
                collected.append(p)

        for pid in self.config["page_ids"]:
            if len(collected) >= max_pages:
                break
            _add_page(self.transport.get_page(page_id=pid))

        for db_id in self.config["database_ids"]:
            cursor: str | None = None
            while len(collected) < max_pages:
                res = self.transport.query_database(database_id=db_id, start_cursor=cursor)
                for p in res.get("results") or []:
                    if isinstance(p, dict):
                        _add_page(p)
                if not res.get("has_more") or not res.get("next_cursor"):
                    break
                cursor = str(res["next_cursor"])

        if not self.config["page_ids"] and not self.config["database_ids"]:
            cursor = None
            while len(collected) < max_pages:
                res = self.transport.search_pages(start_cursor=cursor)
                for p in res.get("results") or []:
                    if isinstance(p, dict):
                        _add_page(p)
                if not res.get("has_more") or not res.get("next_cursor"):
                    break
                cursor = str(res["next_cursor"])

        return collected

    def _fetch_block_tree(
        self, block_id: str, *, depth: int, max_depth: int
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            res = self.transport.get_block_children(block_id=block_id, start_cursor=cursor)
            for blk in res.get("results") or []:
                if not isinstance(blk, dict):
                    continue
                if blk.get("has_children") and depth < max_depth and blk.get("id"):
                    blk["_children"] = self._fetch_block_tree(
                        str(blk["id"]), depth=depth + 1, max_depth=max_depth
                    )
                out.append(blk)
            if not res.get("has_more") or not res.get("next_cursor"):
                break
            cursor = str(res["next_cursor"])
        return out

    def fetch_items(self, *, cursor: Mapping[str, Any] | None = None) -> ConnectorFetchResult:
        prev_pages = dict((cursor or {}).get("pages") or {})
        next_pages: dict[str, dict[str, str]] = {}
        max_depth = int(self.config["max_block_depth"])

        pages = self._collect_pages()
        items: list[ConnectorItem] = []
        skipped_unchanged: set[str] = set()
        fetch_errors: list[dict[str, str]] = []

        for page in pages:
            page_id = str(page.get("id") or "").strip()
            if not page_id:
                continue
            title = _extract_page_title(page)
            filename = _safe_md_filename(title, page_id)
            last_edited = str(page.get("last_edited_time") or "").strip()

            prev_meta = prev_pages.get(page_id)
            if (
                isinstance(prev_meta, Mapping)
                and last_edited
                and prev_meta.get("last_edited_time") == last_edited
            ):
                skipped_unchanged.add(page_id)
                next_pages[page_id] = {"last_edited_time": last_edited}
                continue

            try:
                blocks = self._fetch_block_tree(page_id, depth=1, max_depth=max_depth)
                body_md = blocks_to_markdown(blocks)
                full_md = f"# {title}\n\n{body_md}".strip() + "\n"
            except Exception as exc:
                fetch_errors.append(
                    {"external_id": page_id, "filename": filename, "error": str(exc)}
                )
                continue

            next_pages[page_id] = {"last_edited_time": last_edited}
            items.append(
                ConnectorItem(
                    external_id=page_id,
                    filename=filename,
                    content=full_md.encode("utf-8"),
                    mime_type="text/markdown",
                    metadata={"page_id": page_id, "title": title},
                    last_modified=last_edited or None,
                )
            )

        return ConnectorFetchResult(
            items=items,
            new_cursor={
                "last_synced_at": datetime.now(UTC).isoformat(),
                "pages": next_pages,
            },
            scanned_count=len(pages),
            skipped_unchanged_ids=skipped_unchanged,
            fetch_errors=fetch_errors,
        )
