"""BaseConnector abstraction, LocalDirConnector, and incremental sync engine."""

from __future__ import annotations

import hashlib
import json
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from backend.app.services.ingestion.pipeline import populate_source_chunks_from_parsed
from backend.app.services.ingestion.unified_parser import parse_document_bytes
from backend.db.connector_models import DataSourceConnector, SyncJob
from backend.db.knowledge_models import KnowledgeChunk, KnowledgeSource


@dataclass(frozen=True)
class ConnectorItem:
    external_id: str
    filename: str
    content: bytes


class BaseConnector(ABC):
    """Contract for external knowledge-base connectors."""

    @abstractmethod
    def list_items(self) -> list[ConnectorItem]:
        """Return current items from the external source."""


class LocalDirConnector(BaseConnector):
    """Read UTF-8 text/markdown files from a configured local directory."""

    def __init__(self, root_dir: Path, extensions: tuple[str, ...] = (".md", ".txt")) -> None:
        self.root_dir = root_dir
        self.extensions = extensions

    def list_items(self) -> list[ConnectorItem]:
        if not self.root_dir.is_dir():
            return []
        items: list[ConnectorItem] = []
        for path in sorted(self.root_dir.rglob("*")):
            if path.is_file() and path.suffix.lower() in self.extensions:
                rel = path.relative_to(self.root_dir).as_posix()
                items.append(
                    ConnectorItem(
                        external_id=rel,
                        filename=path.name,
                        content=path.read_bytes(),
                    )
                )
        return items


def sync_connector(
    session: Session,
    *,
    connector: DataSourceConnector,
    impl: BaseConnector,
    settings: Any = None,
    asset_root: Path | None = None,
) -> SyncJob:
    """Incrementally sync items from `impl` into KnowledgeSource/KnowledgeChunk."""
    job = SyncJob(connector_id=connector.id, status="running")
    session.add(job)
    session.flush()

    active_settings = settings if settings is not None else SimpleNamespace(
        docreader_address="",
        docreader_proto_dir="",
        docreader_engine="builtin",
        docreader_timeout=1800.0,
        docreader_tls=False,
        docreader_auth_token="",
        parent_chunk_size=1200,
        parent_chunk_overlap=0,
        child_chunk_size=250,
        child_chunk_overlap=50,
        kb_vlm_enabled=False,
    )
    active_asset_root = asset_root or getattr(
        active_settings, "kb_asset_dir", Path("data/kb_assets")
    )

    try:
        items = impl.list_items()
        existing_rows = list(
            session.scalars(
                select(KnowledgeSource).where(KnowledgeSource.connector_id == connector.id)
            ).all()
        )
        by_ext = {row.external_id: row for row in existing_rows if row.external_id}
        seen_ext: set[str] = set()

        for item in items:
            seen_ext.add(item.external_id)
            sha256 = hashlib.sha256(item.content).hexdigest()
            existing = by_ext.get(item.external_id)
            if (
                existing is not None
                and existing.source_sha256 == sha256
                and existing.status == "ready"
            ):
                continue

            parsed = parse_document_bytes(
                item.content,
                filename=item.filename,
                settings=active_settings,
            )
            if existing is None:
                src = KnowledgeSource(
                    knowledge_base_id=connector.knowledge_base_id,
                    filename=item.filename,
                    source_sha256=sha256,
                    artifact_path=f"connector:{connector.id}/{item.external_id}",
                    source_type="connector",
                    connector_id=connector.id,
                    external_id=item.external_id,
                    status="processing",
                )
                session.add(src)
                session.flush()
                job.added_count += 1
            else:
                src = existing
                src.source_sha256 = sha256
                src.filename = item.filename
                src.status = "processing"
                session.execute(delete(KnowledgeChunk).where(KnowledgeChunk.source_id == src.id))
                session.flush()
                job.updated_count += 1

            populate_source_chunks_from_parsed(
                session,
                src=src,
                knowledge_base_id=connector.knowledge_base_id,
                filename=item.filename,
                parsed=parsed,
                settings=active_settings,
                asset_root=active_asset_root,
            )
            src.status = "ready"

        for ext_id, row in by_ext.items():
            if ext_id not in seen_ext:
                row.status = "deleted"
                job.deleted_count += 1

        job.status = "success"
    except Exception as exc:
        job.status = "failed"
        job.error_message = f"{type(exc).__name__}: {exc}"

    session.flush()
    return job


def build_connector_from_model(connector: DataSourceConnector) -> BaseConnector:
    cfg = json.loads(connector.config_json or "{}")
    if connector.connector_type == "local_dir":
        exts = cfg.get("extensions")
        if isinstance(exts, list) and all(isinstance(e, str) and e.startswith(".") for e in exts):
            return LocalDirConnector(Path(str(cfg.get("path", ""))), extensions=tuple(exts))
        return LocalDirConnector(Path(str(cfg.get("path", ""))))
    raise ValueError(f"Unsupported connector_type: {connector.connector_type}")
