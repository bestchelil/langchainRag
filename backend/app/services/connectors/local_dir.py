"""local_dir 本地沙箱目录连接器：严格受限于允许根目录，防穿越与软链逃逸。"""

from __future__ import annotations

import hashlib
import mimetypes
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from backend.app.config import Settings
from backend.app.services.connectors.base import ConnectorFetchResult, ConnectorItem
from backend.app.services.connectors.security import (
    ConnectorSecurityError,
    validate_local_dir_path,
)
from backend.docparser import SUPPORTED_EXTENSIONS

_DEFAULT_EXTENSIONS = (
    ".txt",
    ".md",
    ".markdown",
    ".pdf",
    ".docx",
    ".xlsx",
    ".html",
    ".htm",
)


def _normalize_extensions(raw: Any) -> list[str]:
    if raw is None:
        return list(_DEFAULT_EXTENSIONS)
    if not isinstance(raw, list) or not raw:
        raise ValueError("extensions 必须是非空扩展名列表")
    out: list[str] = []
    for item in raw:
        ext = str(item or "").strip().lower()
        if not ext.startswith("."):
            ext = f".{ext}"
        if ext not in SUPPORTED_EXTENSIONS:
            raise ValueError(f"不支持的文件扩展名: {ext}")
        if ext not in out:
            out.append(ext)
    return out


def _safe_external_id(rel_posix: str) -> str:
    if len(rel_posix) <= 255:
        return rel_posix
    digest = hashlib.sha256(rel_posix.encode("utf-8")).hexdigest()[:16]
    return f"{rel_posix[:238]}_{digest}"


class LocalDirConnector:
    """只读扫描本地允许根目录下的文档文件。"""

    connector_type = "local_dir"

    def __init__(
        self,
        config: Mapping[str, Any],
        secrets: Mapping[str, Any] | None = None,
        *,
        settings: Settings,
    ) -> None:
        del secrets  # local_dir 不使用凭据
        self.settings = settings
        self.config = self.validate_config(config, {}, settings=settings)

    @classmethod
    def validate_config(
        cls,
        config: Mapping[str, Any],
        secrets: Mapping[str, Any],
        *,
        settings: Settings,
    ) -> dict[str, Any]:
        del secrets
        raw_path = str(config.get("path") or "").strip()
        resolved_dir = validate_local_dir_path(raw_path, settings=settings)
        extensions = _normalize_extensions(config.get("extensions"))
        recursive = bool(config.get("recursive", True))
        max_cap = int(getattr(settings, "connector_max_items_per_sync", 200))
        raw_max = config.get("max_files", min(200, max_cap))
        try:
            max_files = int(raw_max)
        except (TypeError, ValueError) as exc:
            raise ValueError("max_files 必须是整数") from exc
        if max_files < 1 or max_files > max_cap:
            raise ValueError(f"max_files 必须在 1 到 {max_cap} 之间")
        return {
            "path": str(resolved_dir),
            "extensions": extensions,
            "recursive": recursive,
            "max_files": max_files,
        }

    def fetch_items(self, *, cursor: Mapping[str, Any] | None = None) -> ConnectorFetchResult:
        del cursor
        target_dir = validate_local_dir_path(self.config["path"], settings=self.settings)
        allowed_exts = set(self.config["extensions"])
        recursive = bool(self.config["recursive"])
        max_files = int(self.config["max_files"])
        max_bytes = int(getattr(self.settings, "kb_max_upload_bytes", 20 * 1024 * 1024))

        items: list[ConnectorItem] = []
        fetch_errors: list[dict[str, str]] = []
        scanned_count = 0

        def _walk(current: Path) -> None:
            nonlocal scanned_count
            if len(items) >= max_files:
                return
            try:
                entries = sorted(current.iterdir(), key=lambda p: p.name)
            except OSError as exc:
                fetch_errors.append(
                    {"external_id": str(current), "filename": current.name, "error": str(exc)}
                )
                return

            for entry in entries:
                if len(items) >= max_files:
                    break
                if entry.name.startswith("."):
                    continue
                if entry.is_symlink():
                    fetch_errors.append(
                        {
                            "external_id": entry.name,
                            "filename": entry.name,
                            "error": "安全策略拦截：跳过软链接",
                        }
                    )
                    continue
                resolved = entry.resolve()
                if resolved != target_dir and target_dir not in resolved.parents:
                    raise ConnectorSecurityError(f"检测到目录越界: {entry}")
                if entry.is_dir():
                    if recursive:
                        _walk(entry)
                    continue
                if not entry.is_file():
                    continue
                if entry.suffix.lower() not in allowed_exts:
                    continue

                scanned_count += 1
                rel_posix = entry.relative_to(target_dir).as_posix()
                ext_id = _safe_external_id(rel_posix)
                try:
                    size = entry.stat().st_size
                    if size > max_bytes:
                        fetch_errors.append(
                            {
                                "external_id": ext_id,
                                "filename": entry.name,
                                "error": f"文件大小 {size} 超过上限 {max_bytes} 字节",
                            }
                        )
                        continue
                    data = entry.read_bytes()
                except OSError as exc:
                    fetch_errors.append(
                        {"external_id": ext_id, "filename": entry.name, "error": str(exc)}
                    )
                    continue

                mime, _ = mimetypes.guess_type(entry.name)
                items.append(
                    ConnectorItem(
                        external_id=ext_id,
                        filename=entry.name,
                        content=data,
                        mime_type=mime or "application/octet-stream",
                        metadata={"relative_path": rel_posix},
                    )
                )

        _walk(target_dir)
        return ConnectorFetchResult(
            items=items,
            new_cursor={
                "last_scanned_at": datetime.now(UTC).isoformat(),
                "scanned_count": scanned_count,
            },
            scanned_count=scanned_count,
            fetch_errors=fetch_errors,
        )
