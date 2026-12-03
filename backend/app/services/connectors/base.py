"""BaseConnector abstraction, LocalDirConnector, and incremental sync engine."""

from __future__ import annotations

import hashlib
import json
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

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
) -> SyncJob:
    """Incrementally sync items from `impl` into KnowledgeSource/KnowledgeChunk."""
    job = SyncJob(connector_id=connector.id, status="running")
    session.add(job)
    session.flush()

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
            if existing is not None and existing.source_sha256 == sha256:
                continue

            text = item.content.decode("utf-8", errors="replace")
            if existing is None:
                src = KnowledgeSource(
                    knowledge_base_id=connector.knowledge_base_id,
                    filename=item.filename,
                    source_sha256=sha256,
                    artifact_path=f"connector:{connector.id}/{item.external_id}",
                    source_type="connector",
                    connector_id=connector.id,
                    external_id=item.external_id,
                    status="ready",
                )
                session.add(src)
                session.flush()
                session.add(
                    KnowledgeChunk(
                        source_id=src.id,
                        sequence=0,
                        start_offset=0,
                        end_offset=len(text),
                        content=text,
                        locators=[],
                    )
                )
                job.added_count += 1
            else:
                existing.source_sha256 = sha256
                existing.filename = item.filename
                chunk = session.scalar(
                    select(KnowledgeChunk).where(
                        KnowledgeChunk.source_id == existing.id,
                        KnowledgeChunk.sequence == 0,
                    )
                )
                if chunk is not None:
                    chunk.content = text
                    chunk.end_offset = len(text)
                job.updated_count += 1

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
        return LocalDirConnector(Path(str(cfg.get("path", ""))))
    raise ValueError(f"Unsupported connector_type: {connector.connector_type}")
