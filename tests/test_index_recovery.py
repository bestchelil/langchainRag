"""Fault injection uses only temporary SQLite and an in-memory Milvus model."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from backend.app.config import Settings
from backend.app.services import embedding_factory, pipeline, processor, vector_store
from backend.app.services.retrieval_service import _backfill_child_source
from backend.db.base import Base
from backend.db.models import ChunkRole, DocumentChunk, DocumentStatus, TechnicalDocument
from tests.test_vector_store import _FakeEmbedder, _FakeMilvusClient


@pytest.fixture
def tmp_path():
    # Workspace temporary data avoids shared Windows temp ACLs and real services.
    with TemporaryDirectory(dir=Path(__file__).parent, prefix=".recovery-") as directory:
        yield Path(directory)


@pytest.fixture
def environment(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'isolated.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    settings = Settings(
        _env_file=None,
        database_url="sqlite://",
        deepseek_api_key="fake",
        jwt_secret_key="test-secret",
        embedding_dim=4,
        milvus_batch_size=2,
        parent_chunk_size=40,
        child_chunk_size=10,
        child_chunk_overlap=0,
    )
    source = tmp_path / "source.txt"
    source.write_text("这是用于验证恢复的完整文档。" * 30, encoding="utf-8")
    with factory() as session:
        doc = TechnicalDocument(
            filename="source.txt",
            stored_path=str(source),
            content_type="text/plain",
            content_hash="test-only",
            status=DocumentStatus.pending,
        )
        session.add(doc)
        session.commit()
        processor.process_document(session, doc, settings=settings)
        document_id = doc.id
    client = _FakeMilvusClient()
    embedder = _FakeEmbedder()
    with (
        patch.object(processor, "get_settings", return_value=settings),
        patch.object(vector_store, "get_settings", return_value=settings),
        patch.object(vector_store, "get_milvus_client", return_value=client),
        patch.object(embedding_factory, "create_embedding", return_value=embedder),
    ):
        yield factory, settings, document_id, client, embedder, source
    engine.dispose()


def child_ids(session, document_id):
    return set(
        session.scalars(
            select(DocumentChunk.id).where(
                DocumentChunk.document_id == document_id,
                DocumentChunk.chunk_role == ChunkRole.child,
            )
        ).all()
    )


def test_nth_batch_write_then_timeout_restart_replays_same_ids(environment):
    factory, settings, document_id, client, embedder, _ = environment
    original = client.upsert
    calls = 0

    def timeout_after_write(**kwargs):
        nonlocal calls
        calls += 1
        original(**kwargs)
        if calls == 2:
            raise TimeoutError("server wrote second batch; response lost")

    with factory() as session:
        ids = child_ids(session, document_id)
        with patch.object(client, "upsert", side_effect=timeout_after_write):
            with pytest.raises(vector_store.VectorIndexError):
                vector_store.index_document_by_id(session, document_id)
        assert session.get(TechnicalDocument, document_id).indexed_chunk_count == 2
        assert len(client.rows) == 4
    # New session simulates process restart; batch size changed across restart.
    settings.milvus_batch_size = 3
    with (
        factory() as session,
        patch.object(embedder, "embed_documents", wraps=embedder.embed_documents) as embed,
    ):
        with patch.object(
            processor, "_chunk_document", side_effect=AssertionError("must reuse chunks")
        ):
            processor.process_document_by_id(session, document_id)
        result = vector_store.index_document_by_id(session, document_id)
        assert result.status == DocumentStatus.ready
        assert result.indexed_chunk_count == len(ids)
        assert child_ids(session, document_id) == ids
        assert {row["id"] for row in client.rows} == ids
        assert len(client.rows) == len(ids)
        assert sum(len(call.args[0]) for call in embed.call_args_list) == len(ids) - 2
        assert all(len(call.args[0]) <= 3 for call in embed.call_args_list)


def test_exhausted_retries_failed_and_partial_generation_never_recalled(environment):
    factory, _, document_id, client, _, _ = environment
    original = client.upsert

    def write_then_fail(**kwargs):
        original(**kwargs)
        raise TimeoutError("https://secret-provider.invalid?api_key=private-key")

    task = SimpleNamespace(request=SimpleNamespace(retries=8), max_retries=8, retry=Mock())
    with factory() as session, patch.object(client, "upsert", side_effect=write_then_fail):
        with processor.document_lock(session, document_id):
            with pytest.raises(vector_store.VectorIndexError):
                pipeline._ingest_locked(task, session, document_id)
        failed = session.get(TechnicalDocument, document_id)
        assert failed.status == DocumentStatus.failed
        assert "private-key" not in failed.error_message
        assert "secret-provider" not in failed.error_message
        hits = [dict(row) for row in client.rows]
        assert hits
        _backfill_child_source(session, hits)
        assert hits == []
        task.retry.assert_not_called()


def test_ready_requires_exact_strong_content_and_ids(environment):
    factory, _, document_id, client, _, _ = environment
    original = client.upsert

    def corrupt(**kwargs):
        original(**kwargs)
        client.rows[0]["content"] = "corrupt"

    with factory() as session, patch.object(client, "upsert", side_effect=corrupt):
        with pytest.raises(vector_store.VectorIndexError, match="向量索引失败"):
            vector_store.index_document_by_id(session, document_id)
        assert session.get(TechnicalDocument, document_id).status == DocumentStatus.failed


def test_changed_source_rebuild_cleans_only_owned_obsolete_ids(environment):
    factory, _, document_id, client, _, source = environment
    with factory() as session:
        vector_store.index_document_by_id(session, document_id)
        old_ids = child_ids(session, document_id)
        client.rows.append({"id": "other-document-vector", "document_id": "another-document"})
        source.write_text("源文件发生修改，重新建立索引。" * 20, encoding="utf-8")
        processor.process_document_by_id(session, document_id)
        assert session.get(TechnicalDocument, document_id).status == DocumentStatus.pending
        assert not old_ids.intersection(child_ids(session, document_id))
        vector_store.index_document_by_id(session, document_id)
        assert {row["id"] for row in client.rows} == child_ids(session, document_id) | {
            "other-document-vector"
        }


def test_scan_pdf_permanent_and_layout_exception_falls_back(environment):
    factory, settings, document_id, _, _, _ = environment
    with factory() as session:
        doc = session.get(TechnicalDocument, document_id)
        doc.filename = "scan.pdf"
        session.commit()
        with (
            patch.object(processor, "extract_blocks", side_effect=RuntimeError("layout parser")),
            patch.object(processor, "extract_text", return_value="fallback text"),
        ):
            assert processor.process_document(session, doc, settings=settings).chunk_count > 0
        doc.processing_fingerprint = None
        session.commit()
        with (
            patch.object(processor, "extract_blocks", return_value=[]),
            patch.object(processor, "extract_text", return_value=""),
        ):
            with pytest.raises(processor.ProcessError, match="OCR"):
                processor.process_document_by_id(session, document_id)
        assert doc.status == DocumentStatus.failed


def test_retrieval_rejects_stale_id_content_parent_and_pending(environment):
    factory, _, document_id, client, _, _ = environment
    with factory() as session:
        vector_store.index_document_by_id(session, document_id)
        valid = dict(client.rows[0])
        for field, value in (
            ("id", "old-id"),
            ("content", "old content"),
            ("parent_id", "wrong"),
            ("parent_seq", -1),
        ):
            hits = [{**valid, field: value}]
            _backfill_child_source(session, hits)
            assert hits == []
        hits = [dict(valid)]
        _backfill_child_source(session, hits)
        assert len(hits) == 1
        session.get(TechnicalDocument, document_id).status = DocumentStatus.pending
        session.commit()
        _backfill_child_source(session, hits)
        assert hits == []


def test_duplicate_owner_does_not_mark_active_document_failed(environment):
    factory, _, document_id, _, _, _ = environment
    with factory() as owner, factory() as contender:
        with processor.document_lock(owner, document_id):
            with pytest.raises(processor.DocumentBusyError):
                processor.process_document_by_id(contender, document_id)
        assert owner.get(TechnicalDocument, document_id).status == DocumentStatus.pending
