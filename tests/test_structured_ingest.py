"""Exercise the structured path using real PDF/bundle data and isolated stores."""

import json
import shutil
import hashlib
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import fitz
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from backend.app.config import Settings
from backend.app.services import embedding_factory, vector_store
from backend.app.services.processor import ProcessError, process_document_by_id
from backend.app.services.retrieval_service import _backfill_child_source
from backend.app.services.structured_ingest import ingest_structured_pdf, plan_structured_pdf
from backend.db.base import Base
from backend.db.models import ChunkRole, DocumentChunk, DocumentStatus, TechnicalDocument
from tests.test_vector_store import _FakeEmbedder, _FakeMilvusClient

BUNDLE = Path(__file__).resolve().parents[1] / "pdf_analysis" / "out"


def _source() -> Path:
    manifest = BUNDLE / "elements.json"
    if not manifest.is_file():
        pytest.skip("real LVGL analysis artifacts unavailable")
    pdf = Path(json.loads(manifest.read_text(encoding="utf-8"))["pdf"])
    if not pdf.is_file():
        pytest.skip("original LVGL PDF unavailable")
    return pdf


def test_lvgl_ingest_resume_and_sources():
    pdf = _source()
    workspace = Path(__file__).parent / f".structured-ingest-{uuid4().hex}"
    workspace.mkdir()
    engine = create_engine("sqlite://")
    try:
        Base.metadata.create_all(engine)
        settings = Settings(
            _env_file=None, database_url="sqlite://", deepseek_api_key="test",
            jwt_secret_key="test-secret", upload_path=workspace.resolve(),
            embedding_dim=4, milvus_batch_size=19,
        )
        client = _FakeMilvusClient()
        upsert = client.upsert
        calls = 0

        def fail_after_write(**kwargs):
            nonlocal calls
            upsert(**kwargs)
            calls += 1
            if calls == 2:
                raise TimeoutError("ambiguous write on batch 2")

        options = dict(pdf=pdf, bundle=BUNDLE, child_budget=512, settings=settings,
                   rule_version="structured-v1")
        with (
            patch.object(vector_store, "get_milvus_client", return_value=client),
            patch.object(embedding_factory, "create_embedding", return_value=_FakeEmbedder()),
        ):
            with Session(engine) as session:
                with patch.object(client, "upsert", side_effect=fail_after_write):
                    with pytest.raises(vector_store.VectorIndexError):
                        ingest_structured_pdf(session, **options)
                doc = session.scalar(select(TechnicalDocument))
                assert doc.status == DocumentStatus.failed
                assert doc.indexed_chunk_count == 19
                doc_id = doc.id
                before = set(session.scalars(select(DocumentChunk.id)))
                hits = [{k: value for k, value in client.rows[0].items()
                         if k not in {"embedding", "content_tokens"}}]
                _backfill_child_source(session, hits)
                assert hits == []
            with Session(engine) as session:
                doc = ingest_structured_pdf(session, **options)
                assert doc.id == doc_id
                assert doc.status == DocumentStatus.ready
                assert doc.indexed_chunk_count == doc.chunk_count == len(client.rows)
                assert before == set(session.scalars(select(DocumentChunk.id)))
                parents = list(session.scalars(select(DocumentChunk).where(
                    DocumentChunk.chunk_role == ChunkRole.parent,
                )))
                assert sum(p.block_type == "code" for p in parents) == 23
                assert sum(p.block_type == "table" for p in parents) == 17
                assert sum(p.block_type == "image" for p in parents) == 26
                assert sum(p.block_type == "code" and len(p.source_metadata["pages"]) > 1
                           for p in parents) == 7
                table = next(p for p in parents if p.anchor_id == "table:T06")
                assert table.source_metadata["pages"] == [25, 26]
                assert len(table.source_metadata["metadata"]["rows"]) == 23
                table_rows = [r for r in client.rows if r["parent_id"] == table.id]
                hits = [{k: value for k, value in r.items()
                         if k not in {"embedding", "content_tokens"}} for r in table_rows]
                _backfill_child_source(session, hits)
                assert any(h["source_metadata"]["pages"] == [26] for h in hits)
                assert len(list((workspace / "structured-assets").iterdir())) == 26
                for image in [p for p in parents if p.block_type == "image"]:
                    assert (workspace / image.source_metadata["metadata"]["asset_key"]).is_file()
                with pytest.raises(ProcessError, match="结构化入库"):
                    process_document_by_id(session, doc.id)
                assert doc.status == DocumentStatus.ready
                assert ingest_structured_pdf(session, **options).id == doc_id
                assert before == set(session.scalars(select(DocumentChunk.id)))
                with pytest.raises(ValueError, match="--replace"):
                    ingest_structured_pdf(session, **{**options, "child_budget": 600})
                assert doc.status == DocumentStatus.ready
    finally:
        engine.dispose()
        shutil.rmtree(workspace)


def test_v2_ingest_requires_explicit_replace_and_persists_graph(tmp_path):
    pdf = tmp_path / "fixture.pdf"
    with fitz.open() as document:
        document.new_page()
        document.save(pdf)
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    elements = {
        "pdf": str(pdf), "page_count": 1,
        "elements": [
            {"type": "paragraph", "text": "The example follows:",
             "bbox": [10, 25, 160, 40], "page": 1},
            {"type": "code", "text": "int fixture(void) { return 10; }",
             "bbox": [10, 42, 180, 55], "page": 1, "pages": [1], "split_across_pages": False},
        ],
    }
    for name, payload in {
        "elements.json": elements, "tables.normalized.json": {"tables": []},
        "images.json": [], "code_continuity.json": [],
    }.items():
        (bundle / name).write_text(json.dumps(payload), encoding="utf-8")

    settings = Settings(
        _env_file=None, database_url="sqlite://", deepseek_api_key="test",
        jwt_secret_key="test-secret", upload_path=tmp_path / "uploads", embedding_dim=4,
    )
    engine = create_engine("sqlite://")
    try:
        Base.metadata.create_all(engine)
        client = _FakeMilvusClient()
        with (
            patch.object(vector_store, "get_milvus_client", return_value=client),
            patch.object(embedding_factory, "create_embedding", return_value=_FakeEmbedder()),
            Session(engine) as session,
        ):
            options = dict(pdf=pdf, bundle=bundle, settings=settings)
            old = ingest_structured_pdf(session, **options, rule_version="structured-v1")
            old_version = old.index_version
            assert all(row.atom_id is None for row in session.scalars(select(DocumentChunk)))
            with pytest.raises(ValueError, match="--replace"):
                ingest_structured_pdf(session, **options)
            assert old.status == DocumentStatus.ready

            current = ingest_structured_pdf(session, **options, replace_existing=True)
            assert current.id == old.id and current.index_version == old_version + 1
            children = list(session.scalars(select(DocumentChunk).where(
                DocumentChunk.chunk_role == ChunkRole.child,
            )))
            assert len(children) == current.chunk_count == len(client.rows)
            assert all(row.atom_id == row.source_metadata["atom_id"] and row.section_key
                       and row.doc_order is not None for row in children)
            by_id = {row.id for row in children}
            repeat = ingest_structured_pdf(session, **options, overlap=1)
            assert repeat.index_version == old_version + 1
            assert by_id == set(session.scalars(select(DocumentChunk.id).where(
                DocumentChunk.chunk_role == ChunkRole.child,
            )))
    finally:
        engine.dispose()


def test_lvgl_plan_is_deterministic_and_read_only():
    pdf = _source()
    first = plan_structured_pdf(pdf, BUNDLE)
    second = plan_structured_pdf(pdf, BUNDLE)
    assert first == second
    assert first[2] and first[3]
    assert all(c.token_count <= 512 for p in first[2] for c in p.children)


def test_v2_enrichment_json_consumed_and_identity_checked(tmp_path):
    pdf = tmp_path / "fixture.pdf"
    with fitz.open() as document:
        document.new_page()
        document.save(pdf)
    document_key = hashlib.file_digest(pdf.open("rb"), "sha256").hexdigest()
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    elements = {
        "pdf": str(pdf), "page_count": 1,
        "elements": [
            {"type": "paragraph", "text": "The example follows:",
             "bbox": [10, 25, 160, 40], "page": 1},
            {"type": "code", "text": "int fixture(void) { return 10; }",
             "bbox": [10, 42, 180, 55], "page": 1, "pages": [1], "split_across_pages": False},
        ],
    }
    for name, payload in {
        "elements.json": elements, "tables.normalized.json": {"tables": []},
        "images.json": [], "code_continuity.json": [],
    }.items():
        (bundle / name).write_text(json.dumps(payload), encoding="utf-8")

    _, _, parents, _ = plan_structured_pdf(pdf, bundle)
    code_atom_id = next(
        c.source_metadata["atom_id"]
        for p in parents for c in p.children
        if c.source_metadata["strategy"].startswith("code")
    )
    enrichment = bundle / "enrichment.json"
    enrichment.write_text(json.dumps({
        "model": "deepseek-v4.1-flash", "document_key": document_key,
        "descriptions": {code_atom_id: {"text": "初始化一个整数并返回 10。", "kind": "code"}},
    }), encoding="utf-8")

    _, _, parents2, _ = plan_structured_pdf(pdf, bundle, enrichment=enrichment)
    descriptions = [c for p in parents2 for c in p.children
                    if c.source_metadata["strategy"] == "ai_description"]
    assert len(descriptions) == 1
    assert descriptions[0].source_metadata["atom_id"] == code_atom_id
    assert descriptions[0].source_metadata["description_kind"] == "code"
    assert "初始化一个整数并返回 10。" in descriptions[0].content

    bad = bundle / "bad.json"
    bad.write_text(json.dumps({"model": "m", "document_key": "0" * 64,
                               "descriptions": {code_atom_id: {"text": "x"}}}), encoding="utf-8")
    with pytest.raises(ValueError, match="document_key"):
        plan_structured_pdf(pdf, bundle, enrichment=bad)
    with pytest.raises(ValueError, match="structured-v2"):
        plan_structured_pdf(pdf, bundle, enrichment=enrichment, rule_version="structured-v1")
