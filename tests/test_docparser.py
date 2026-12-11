"""Phase 1 docparser component and ingestion pipeline unit tests."""

from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.services.ingestion.pipeline import ingest_kb_document
from backend.db.knowledge_models import KnowledgeBase, KnowledgeChunk, KnowledgeSource
from backend.docparser import (
    DocumentTooLargeError,
    InvalidDocumentError,
    ParserConfig,
    UnsupportedFormatError,
    parse_document,
)
from tests.conftest import make_test_settings


def test_parse_markdown_and_text() -> None:
    parsed = parse_document(b"# Title\n\nHello **docparser**.\n", filename="note.md")
    assert "Hello **docparser**." in parsed.markdown
    assert parsed.metadata.get("engine") == "local-text"
    assert parsed.source_sha256


def test_parse_validation_errors() -> None:
    with pytest.raises(UnsupportedFormatError):
        parse_document(b"hello", filename="archive.zip")

    with pytest.raises(InvalidDocumentError):
        parse_document(b"not a pdf binary", filename="bad.pdf")

    cfg = ParserConfig(max_file_bytes=4)
    with pytest.raises(DocumentTooLargeError):
        parse_document(b"12345", filename="big.txt", config=cfg)


def test_ingest_kb_document_and_dedup(db_session: Session, tmp_path: Path) -> None:
    kb = KnowledgeBase(name="docparser-kb", created_by="user-1")
    db_session.add(kb)
    db_session.flush()

    settings = make_test_settings()
    content = "# Section 1\n\n这是用于测试文档入库链路的正文内容。\n".encode()

    first = ingest_kb_document(
        db_session,
        knowledge_base_id=kb.id,
        filename="guide.md",
        content=content,
        settings=settings,
        asset_root=tmp_path,
    )
    assert first.status == "ready"
    assert first.parent_count >= 1
    assert first.child_count >= 1

    dup = ingest_kb_document(
        db_session,
        knowledge_base_id=kb.id,
        filename="guide.md",
        content=content,
        settings=settings,
        asset_root=tmp_path,
    )
    assert dup.source_id == first.source_id
    assert dup.parent_count == first.parent_count
    assert dup.child_count == first.child_count

    reparsed = ingest_kb_document(
        db_session,
        knowledge_base_id=kb.id,
        filename="guide_v2.md",
        content=content,
        settings=settings,
        asset_root=tmp_path,
        force_reparse=True,
    )
    assert reparsed.source_id == first.source_id
    src = db_session.get(KnowledgeSource, first.source_id)
    assert src is not None
    assert src.filename == "guide_v2.md"
    chunks = list(
        db_session.scalars(select(KnowledgeChunk).where(KnowledgeChunk.source_id == src.id))
    )
    assert len(chunks) == reparsed.parent_count + reparsed.child_count
