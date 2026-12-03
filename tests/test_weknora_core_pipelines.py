"""End-to-end tests for WeKnora-aligned Parsing, Wiki, and GraphRAG pipelines."""

import json
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.app.services.graph_rag import extract_graph_two_stage, graph_search
from backend.app.services.ingestion import ingest_kb_document, rewrite_images_and_remap_spans
from backend.app.services.weknora_reader import ParsedDocument, ParsedImage, SourceSpan
from backend.app.services.wiki_ingest import ingest_kb_wiki
from backend.app.services.wiki_linkify import LinkRef, linkify_content
from backend.app.services.wiki_lint import lint_kb_wiki
from backend.db.graph_models import KgEntity, KgRelation
from backend.db.knowledge_models import KnowledgeBase, KnowledgeChunk, KnowledgeSource
from backend.db.wiki_models import WikiPage, WikiRevision


def test_parsing_pipeline_rewrites_images_remaps_spans_and_creates_parent_child(
    tmp_path, monkeypatch
):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    KnowledgeBase.__table__.create(engine)
    KnowledgeSource.__table__.create(engine)
    KnowledgeChunk.__table__.create(engine)

    with Session(engine) as s:
        s.add(KnowledgeBase(id="kb1", name="KB1", created_by="u1"))
        s.commit()

    md = "Intro text.\n\n![arch](img0.png)\n\nFooter text."
    idx_footer = md.index("Footer text.")
    spans = (
        SourceSpan(start=0, end=11, locator_json=json.dumps({"page": 1})),
        SourceSpan(start=idx_footer, end=len(md), locator_json=json.dumps({"page": 2})),
    )
    parsed = ParsedDocument(
        markdown=md,
        metadata={"engine": "builtin"},
        sources=spans,
        images=(
            ParsedImage(
                filename="arch.png",
                original_ref="img0.png",
                mime_type="image/png",
                storage_key="",
                data=b"\x89PNG\r\n\x1a\n",
            ),
        ),
        source_sha256="a" * 64,
    )

    rewritten, remapped = rewrite_images_and_remap_spans(
        md, spans, {"img0.png": "/api/knowledge-bases/kb1/assets/s1/0000_arch.png"}
    )
    assert "/api/knowledge-bases/kb1/assets/s1/0000_arch.png" in rewritten
    assert rewritten[remapped[1].start : remapped[1].end] == "Footer text."

    monkeypatch.setattr(
        "backend.app.services.ingestion.pipeline.parse_document_bytes",
        lambda *args, **kwargs: parsed,
    )
    settings = SimpleNamespace(
        parent_chunk_size=1200,
        parent_chunk_overlap=0,
        child_chunk_size=250,
        child_chunk_overlap=50,
    )

    with Session(engine) as s:
        res = ingest_kb_document(
            s,
            knowledge_base_id="kb1",
            filename="manual.pdf",
            content=b"%PDF-1.4-bytes",
            settings=settings,
            asset_root=tmp_path,
            vlm_fn=lambda img: f"Architecture diagram ({img.filename})",
        )
        s.commit()
        assert res.status == "ready"
        assert res.image_count == 1
        assert res.parent_count >= 1
        assert res.child_count >= 2  # text child + image caption child

        chunks = list(
            s.scalars(
                select(KnowledgeChunk)
                .where(KnowledgeChunk.source_id == res.source_id)
                .order_by(KnowledgeChunk.sequence)
            ).all()
        )
        assert any(c.block_type == "image" and "Architecture diagram" in c.content for c in chunks)
        assert (tmp_path / "kb1" / res.source_id / "0000_arch.png").is_file()

        # Idempotent re-ingest by SHA-256
        res2 = ingest_kb_document(
            s,
            knowledge_base_id="kb1",
            filename="manual.pdf",
            content=b"%PDF-1.4-bytes",
            settings=settings,
            asset_root=tmp_path,
        )
        assert res2.source_id == res.source_id

    engine.dispose()


def test_wiki_linkify_skips_code_and_single_han():
    content = (
        "ESP32-S3 uses SPI0.\n"
        "`SPI0` inside inline code.\n"
        "```python\nSPI0 = 1\n```\n"
        "单字风不该被链接。\n"
        "ESP32-S3x should not match ESP32-S3."
    )
    refs = [
        LinkRef(slug="spi0", match_text="SPI0"),
        LinkRef(slug="esp32-s3", match_text="ESP32-S3"),
        LinkRef(slug="wind", match_text="风"),
        LinkRef(slug="self", match_text="uses"),
    ]
    out, changed = linkify_content(content, refs, self_slug="self")
    assert changed is True
    assert "[[esp32-s3|ESP32-S3]] uses [[spi0|SPI0]]." in out
    assert "`SPI0` inside inline code." in out
    assert "单字风不该被链接。" in out
    assert "ESP32-S3x" in out


@pytest.mark.anyio
async def test_wiki_ingest_and_lint():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    KnowledgeBase.__table__.create(engine)
    KnowledgeSource.__table__.create(engine)
    KnowledgeChunk.__table__.create(engine)
    WikiPage.__table__.create(engine)
    WikiRevision.__table__.create(engine)

    with Session(engine) as s:
        s.add(KnowledgeBase(id="kb1", name="KB1", created_by="u1"))
        s.add(
            KnowledgeSource(
                id="s1",
                knowledge_base_id="kb1",
                filename="a.md",
                source_sha256="a" * 64,
                artifact_path="p",
                status="ready",
            )
        )
        s.flush()
        s.add_all([
            KnowledgeChunk(
                id="c1",
                source_id="s1",
                sequence=0,
                start_offset=0,
                end_offset=20,
                content="LVGL relies on TickTimer.",
                locators=[],
            ),
            KnowledgeChunk(
                id="c2",
                source_id="s1",
                sequence=1,
                start_offset=21,
                end_offset=45,
                content="TickTimer runs at 5ms.",
                locators=[],
            ),
        ])
        s.commit()

        responses = iter([
            json.dumps([
                {"title": "LVGL", "page_type": "concept", "chunk_ids": ["c1"]},
                {"title": "TickTimer", "page_type": "entity", "chunk_ids": ["c2"]},
            ]),
            "# LVGL\n\nLVGL relies on TickTimer for refresh.",
            "# TickTimer\n\nTickTimer runs at 5ms.",
        ])

        async def fake_llm(_prompt: str) -> str:
            return next(responses)

        summary = await ingest_kb_wiki(s, knowledge_base_id="kb1", invoke_fn=fake_llm)
        s.commit()
        assert summary.created_pages == 2
        assert summary.linkified_pages >= 1

        lvgl_page = s.scalar(select(WikiPage).where(WikiPage.slug == "lvgl"))
        assert "[[ticktimer|TickTimer]]" in lvgl_page.content

        # Add a broken link to verify lint catches it
        lvgl_page.content += "\nSee [[missing-page]]."
        s.commit()
        issues = lint_kb_wiki(s, "kb1")
        issue_types = {i.issue_type for i in issues}
        assert "broken_link" in issue_types
        assert "orphan_page" in issue_types

    engine.dispose()


def test_graph_two_stage_extraction_and_provenance_search():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    KnowledgeBase.__table__.create(engine)
    KnowledgeSource.__table__.create(engine)
    KnowledgeChunk.__table__.create(engine)
    KgEntity.__table__.create(engine)
    KgRelation.__table__.create(engine)

    with Session(engine) as s:
        s.add(KnowledgeBase(id="kb1", name="KB1", created_by="u1"))
        s.add(
            KnowledgeSource(
                id="s1",
                knowledge_base_id="kb1",
                filename="soc.md",
                source_sha256="b" * 64,
                artifact_path="p",
                status="ready",
            )
        )
        s.flush()
        s.add(
            KnowledgeChunk(
                id="c1",
                source_id="s1",
                sequence=0,
                start_offset=0,
                end_offset=30,
                content="ESP32-S3 integrates Xtensa LX7.",
                locators=[],
                page=4,
            )
        )
        s.commit()

        turns = iter([
            json.dumps([
                {"title": "ESP32-S3", "type": "Product", "description": "MCU"},
                {"title": "Xtensa LX7", "type": "Concept", "description": "CPU core"},
                {"title": "Ignored", "type": "InvalidType", "description": "bad"},
            ]),
            json.dumps([
                {
                    "source": "ESP32-S3",
                    "target": "Xtensa LX7",
                    "description": "integrates dual-core",
                    "strength": 9,
                }
            ]),
        ])

        entities, relations = extract_graph_two_stage(
            s,
            knowledge_base_id="kb1",
            chunk_id="c1",
            content="ESP32-S3 integrates Xtensa LX7.",
            invoke_fn=lambda _p: next(turns),
        )
        s.commit()
        assert [e.title for e in entities] == ["ESP32-S3", "Xtensa LX7"]
        assert len(relations) == 1

        res = graph_search(s, knowledge_base_id="kb1", query_terms=["ESP32-S3"], hops=1)
        assert len(res.entities) == 2
        assert res.relations[0]["weight"] > 1.0
        assert len(res.source_chunks) == 1
        assert res.source_chunks[0]["filename"] == "soc.md"
        assert res.source_chunks[0]["page"] == 4
        assert res.meta["truncated"] is False

    engine.dispose()
