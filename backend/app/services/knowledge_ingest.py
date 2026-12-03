"""Transactional orchestration for isolated knowledge sources.

The caller must authorize access. No vector store, model, or legacy tables are touched.
"""

import hashlib
import uuid
from pathlib import Path
from sqlalchemy.orm import Session

from backend.app.services import weknora_grpc
from backend.app.services.knowledge_chunks import create_source_chunks
from backend.app.services.knowledge_isolation import ValidatedSnapshot
from backend.app.services.knowledge_source_import import register_source
from backend.app.services.weknora_reader import ParsedDocument
from backend.db.knowledge_models import KnowledgeSource


def ingest_text_upload(
    session: Session, *, knowledge_base_id: str, filename: str, data: bytes
) -> KnowledgeSource:
    """Decode a bounded UTF-8 upload and stage isolated records in one transaction.

    No snapshot is persisted; artifact_path is an opaque run identifier, not a path.
    The caller must rollback on any exception and commit only after success.
    """
    if (
        not filename
        or len(filename) > 255
        or any(c in filename for c in "/\\\\")
        or any(ord(c) < 32 for c in filename)
    ):
        raise ValueError("invalid filename")
    if not filename.lower().endswith(".txt"):
        raise ValueError("only UTF-8 text files are supported")
    if not data or len(data) > 2 * 1024 * 1024:
        raise ValueError("invalid upload size")
    markdown = data.decode("utf-8")
    if not markdown.strip() or "\x00" in markdown:
        raise ValueError("invalid text content")
    digest = hashlib.sha256(data).hexdigest()
    snapshot = ValidatedSnapshot(
        markdown,
        hashlib.sha256(markdown.encode("utf-8")).hexdigest(),
        "utf8-text",
        digest,
        uuid.uuid4().hex,
    )
    return ingest_validated_snapshot(
        session,
        knowledge_base_id=knowledge_base_id,
        filename=filename,
        source_sha256=digest,
        snapshot=snapshot,
    )


def parse_pdf_upload(*, filename: str, data: bytes, settings) -> ValidatedSnapshot:
    """Parse trusted-service output without opening a database session.

    The digest binds the exact uploaded bytes to transport output, not to parser
    authenticity. The configured parser and generated protocol must be trusted.
    Upload bytes remain in memory; no reusable artifact or locator is persisted.
    """
    if (
        not filename
        or len(filename) > 255
        or any(c in filename for c in "/\\\\")
        or any(ord(c) < 32 or ord(c) == 127 for c in filename)
        or not filename.lower().endswith(".pdf")
    ):
        raise ValueError("invalid PDF filename")
    if not data.startswith(b"%PDF-") or len(data) > settings.isolated_pdf_max_bytes:
        raise ValueError("invalid PDF upload")
    digest = hashlib.sha256(data).hexdigest()
    protocol = weknora_grpc.load_protocol(Path(settings.isolated_pdf_proto_dir))
    parsed = weknora_grpc.parse_bytes(
        settings.isolated_pdf_grpc_address,
        data,
        file_name=filename,
        protocol=protocol,
        timeout=settings.isolated_pdf_grpc_timeout,
        tls=settings.isolated_pdf_grpc_tls,
        token=settings.isolated_pdf_grpc_token,
        max_file_bytes=settings.isolated_pdf_max_bytes,
        engine="builtin",
    )
    if parsed.source_sha256 != digest:
        raise ValueError("parser source provenance mismatch")
    markdown = parsed.markdown
    if (
        not isinstance(markdown, str)
        or not markdown.strip()
        or "\x00" in markdown
        or len(markdown.encode("utf-8")) > 10 * 1024 * 1024
    ):
        raise ValueError("invalid parser output")
    snapshot = ValidatedSnapshot(
        markdown,
        hashlib.sha256(markdown.encode("utf-8")).hexdigest(),
        "weknora-builtin",
        digest,
        uuid.uuid4().hex,
    )
    return snapshot


def ingest_validated_snapshot(
    session: Session,
    *,
    knowledge_base_id: str,
    filename: str,
    source_sha256: str,
    snapshot: ValidatedSnapshot,
    chunk_size: int = 1000,
) -> KnowledgeSource:
    """Add source and chunks to the caller's transaction, without committing.

    Any exception requires the caller to roll back the entire transaction. This
    intentionally avoids nested savepoints, whose SQLite legacy-driver behavior
    can make outer rollbacks ineffective. Source bytes and snapshot authenticity
    must be verified by the caller; hashes alone are not authentication.
    """
    if snapshot.snapshot_id is None:
        raise ValueError("validated snapshot identifier is required")
    source = register_source(
        session,
        knowledge_base_id=knowledge_base_id,
        filename=filename,
        source_sha256=source_sha256,
        snapshot_id=snapshot.snapshot_id,
        snapshot=snapshot,
    )
    parsed = ParsedDocument(
        snapshot.markdown,
        {},
        (),
        (),
        snapshot.source_sha256,
    )
    create_source_chunks(
        session,
        knowledge_base_id=knowledge_base_id,
        source_id=source.id,
        parsed=parsed,
        snapshot=snapshot,
        chunk_size=chunk_size,
    )
    return source
