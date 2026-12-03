"""Phase 2 tests: GraphRAG migration/extraction/retrieval, Reranker/MMR, and Unified Parser."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.app.services.graph_rag import extract_and_store_triples, graph_search
from backend.app.services.ingestion import UnsupportedFormatError, parse_document_bytes
from backend.app.services.reranker import mmr_rerank, rerank_hits
from backend.app.services.weknora_reader import ParsedDocument
from backend.db.graph_models import KgEntity, KgRelation
from backend.db.knowledge_models import KnowledgeBase


def test_phase2_graph_migration_upgrade_and_downgrade():
    root = Path(__file__).resolve().parents[1] / "migrations" / "versions"
    paths = [
        root / "e6f7a8b9c0d1_knowledge_base.py",
        root / "f7a8b9c0d1e2_knowledge_chunk.py",
        root / "a8b9c0d1e2f3_phase1_kb_tenant_generation.py",
        root / "b9c0d1e2f3a4_phase2_graph_rag.py",
    ]
    engine = create_engine("sqlite://")
    modules = []
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE user (id VARCHAR(36) PRIMARY KEY, username VARCHAR(50) NOT NULL)"
        )
        for idx, path in enumerate(paths):
            spec = importlib.util.spec_from_file_location(f"p2_mig_{idx}", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            mod.op = Operations(MigrationContext.configure(conn))
            mod.upgrade()
            modules.append(mod)

        insp = inspect(conn)
        tables = set(insp.get_table_names())
        assert {"kg_entity", "kg_relation"}.issubset(tables)

        modules[-1].downgrade()
        tables_after = set(inspect(conn).get_table_names())
        assert "kg_entity" not in tables_after
        assert "kg_relation" not in tables_after
    engine.dispose()


def test_mmr_rerank_promotes_diversity_and_external_rerank_falls_back():
    hits = [
        {"id": "1", "content": "LVGL timer tick period configuration", "rrf_score": 0.90},
        {"id": "2", "content": "LVGL timer tick period configuration details", "rrf_score": 0.89},
        {"id": "3", "content": "FreeRTOS heap_4 memory allocation", "rrf_score": 0.88},
    ]
    mmr = mmr_rerank(hits, top_k=2, lambda_mult=0.5)
    assert [h["id"] for h in mmr] == ["1", "3"]

    settings = SimpleNamespace(
        rerank_enabled=True,
        rerank_base_url="http://rerank.invalid",
        rerank_api_key="k",
        rerank_model="bge-reranker",
        mmr_lambda=0.7,
    )
    called = []

    def fake_post(url, headers, payload):
        called.append((url, payload["model"]))
        return {
            "results": [
                {"index": 2, "relevance_score": 0.99},
                {"index": 0, "relevance_score": 0.8},
            ]
        }

    ext = rerank_hits("heap", hits, top_k=2, settings=settings, http_post=fake_post)
    assert called == [("http://rerank.invalid/rerank", "bge-reranker")]
    assert [h["id"] for h in ext] == ["3", "1"]

    def failing_post(url, headers, payload):
        raise TimeoutError("down")

    fallback = rerank_hits("heap", hits, top_k=2, settings=settings, http_post=failing_post)
    assert len(fallback) == 2


def test_graph_rag_extract_store_and_multihop_isolation():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    KnowledgeBase.__table__.create(engine)
    KgEntity.__table__.create(engine)
    KgRelation.__table__.create(engine)

    with Session(engine) as session:
        session.add_all([
            KnowledgeBase(id="kb1", name="KB1", created_by="u1"),
            KnowledgeBase(id="kb2", name="KB2", created_by="u1"),
        ])
        session.commit()

        def fake_llm(_prompt: str) -> str:
            return (
                '```json\n'
                '[{"subject": "ESP32-S3", "predicate": "uses", "object": "SPI0", '
                '"subject_type": "chip", "object_type": "bus"},'
                '{"subject": "SPI0", "predicate": "connects_to", "object": "Flash", '
                '"subject_type": "bus", "object_type": "memory"}]\n'
                '```'
            )

        triples = extract_and_store_triples(
            session,
            knowledge_base_id="kb1",
            chunk_id="chunk-1",
            content="ESP32-S3 uses SPI0 which connects to Flash.",
            invoke_fn=fake_llm,
        )
        assert len(triples) == 2
        session.commit()

        # 2-hop search from ESP32-S3 reaches Flash via SPI0
        res = graph_search(session, knowledge_base_id="kb1", query_terms=["ESP32-S3"], hops=2)
        names = {e["name"] for e in res.entities}
        assert names == {"ESP32-S3", "SPI0", "Flash"}
        assert res.chunk_ids == ["chunk-1"]
        assert len(res.relations) == 2

        # Cross-KB isolation
        res_kb2 = graph_search(session, knowledge_base_id="kb2", query_terms=["ESP32-S3"], hops=2)
        assert res_kb2.entities == []
        assert res_kb2.chunk_ids == []

    engine.dispose()


def test_unified_parser_local_and_grpc_dispatch(monkeypatch):
    local_settings = SimpleNamespace(
        docreader_address="",
        docreader_proto_dir="",
    )
    doc = parse_document_bytes(
        b"# Title\n\nHello WeKnora", filename="note.md", settings=local_settings
    )
    assert doc.markdown.startswith("# Title")
    assert doc.metadata["engine"] == "local-text"
    assert len(doc.source_sha256) == 64

    with pytest.raises(UnsupportedFormatError):
        parse_document_bytes(b"data", filename="archive.zip", settings=local_settings)

    grpc_settings = SimpleNamespace(
        docreader_address="127.0.0.1:50051",
        docreader_proto_dir="trusted_proto",
        docreader_timeout=60.0,
        docreader_tls=False,
        docreader_auth_token="",
        docreader_engine="builtin",
    )
    monkeypatch.setattr(
        "backend.app.services.weknora_grpc.load_protocol",
        lambda path: SimpleNamespace(),
    )
    monkeypatch.setattr(
        "backend.app.services.weknora_grpc.parse_bytes",
        lambda address, content, **kwargs: ParsedDocument(
            markdown="grpc-md",
            metadata={"engine": kwargs["engine"]},
            sources=(),
            images=(),
            source_sha256="abc",
        ),
    )
    grpc_doc = parse_document_bytes(b"%PDF-1.4", filename="a.pdf", settings=grpc_settings)
    assert grpc_doc.markdown == "grpc-md"
    assert grpc_doc.metadata["engine"] == "builtin"
