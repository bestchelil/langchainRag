"""Milestone 2 tests: GraphRAG extraction/retraction, provenance search, config, and API."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import cast

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Table, create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.app.agent.tools import build_kb_tools
from backend.app.api.graph import router as graph_router
from backend.app.config import get_settings
from backend.app.security import get_current_user
from backend.app.services.graph_rag import delete_source_graph, extract_source_graph
from backend.db.graph_models import KgEntity, KgRelation
from backend.db.knowledge_models import (
    KbRole,
    KnowledgeBase,
    KnowledgeBaseMember,
    KnowledgeChunk,
    KnowledgeSource,
)
from backend.db.models import Role, User
from backend.db.session import get_db


def test_source_graph_extract_dedup_and_retraction_on_delete():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    for tbl in (
        KnowledgeBase.__table__,
        KnowledgeSource.__table__,
        KnowledgeChunk.__table__,
        KgEntity.__table__,
        KgRelation.__table__,
    ):
        cast(Table, tbl).create(engine)

    with Session(engine) as s:
        s.add(KnowledgeBase(id="kb1", name="KB1", created_by="u1"))
        s.add_all([
            KnowledgeSource(
                id="s1",
                knowledge_base_id="kb1",
                filename="a.md",
                source_sha256="a" * 64,
                artifact_path="a",
                status="ready",
            ),
            KnowledgeSource(
                id="s2",
                knowledge_base_id="kb1",
                filename="b.md",
                source_sha256="b" * 64,
                artifact_path="b",
                status="ready",
            ),
        ])
        s.add_all([
            KnowledgeChunk(
                id="c1",
                source_id="s1",
                sequence=0,
                start_offset=0,
                end_offset=30,
                content="Redis caches sessions for FastAPI.",
                locators=[],
                chunk_role="child",
            ),
            KnowledgeChunk(
                id="c2",
                source_id="s2",
                sequence=0,
                start_offset=0,
                end_offset=28,
                content="FastAPI routes HTTP queries.",
                locators=[],
                chunk_role="child",
            ),
        ])
        s.commit()

        def llm_s1(prompt: str) -> str:
            if "Extract all entities" in prompt:
                return json.dumps([
                    {"title": "Redis", "type": "Product", "description": "Cache"},
                    {"title": "FastAPI", "type": "Product", "description": "Web framework"},
                ])
            return json.dumps([
                {"source": "Redis", "target": "FastAPI", "description": "caches_for", "strength": 8}
            ])

        def llm_s2(prompt: str) -> str:
            if "Extract all entities" in prompt:
                return json.dumps([
                    {"title": "FastAPI", "type": "Product", "description": "API server"},
                    {"title": "HTTP", "type": "Concept", "description": "Protocol"},
                ])
            return json.dumps([
                {"source": "FastAPI", "target": "HTTP", "description": "handles", "strength": 7}
            ])

        stats1 = extract_source_graph(s, knowledge_base_id="kb1", source_id="s1", invoke_fn=llm_s1)
        stats2 = extract_source_graph(s, knowledge_base_id="kb1", source_id="s2", invoke_fn=llm_s2)
        s.commit()
        assert stats1["relations_extracted"] == 1
        assert stats2["relations_extracted"] == 1
        assert len(s.scalars(select(KgEntity)).all()) == 3  # Redis, FastAPI, HTTP

        # Retracting s1 deletes Redis & Redis->FastAPI, keeps FastAPI (backed by s2) & HTTP.
        del_stats = delete_source_graph(s, knowledge_base_id="kb1", source_id="s1")
        s.commit()
        assert del_stats == {"deleted_entities": 1, "deleted_relations": 1}
        remaining = {e.name for e in s.scalars(select(KgEntity)).all()}
        assert remaining == {"FastAPI", "HTTP"}

    engine.dispose()


def test_graph_http_endpoints_and_agent_truncation_warning():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    for tbl in (
        KnowledgeBase.__table__,
        KnowledgeBaseMember.__table__,
        KnowledgeSource.__table__,
        KnowledgeChunk.__table__,
        KgEntity.__table__,
        KgRelation.__table__,
    ):
        cast(Table, tbl).create(engine)

    with Session(engine) as s:
        s.add(KnowledgeBase(id="kb1", name="KB1", created_by="owner-1"))
        s.add(KnowledgeBaseMember(knowledge_base_id="kb1", user_id="viewer-1", role=KbRole.viewer))
        s.add(KnowledgeBaseMember(knowledge_base_id="kb1", user_id="editor-1", role=KbRole.editor))
        s.add(
            KnowledgeSource(
                id="s1",
                knowledge_base_id="kb1",
                filename="soc.md",
                source_sha256="a" * 64,
                artifact_path="p",
                status="ready",
            )
        )
        s.add(
            KnowledgeChunk(
                id="c1",
                source_id="s1",
                sequence=0,
                start_offset=0,
                end_offset=20,
                content="ESP32 uses SPI0.",
                locators=[],
                page=2,
            )
        )
        e1 = KgEntity(
            id="e1",
            knowledge_base_id="kb1",
            name="ESP32",
            entity_type="Product",
            source_chunk_ids=["c1"],
        )
        e2 = KgEntity(
            id="e2",
            knowledge_base_id="kb1",
            name="SPI0",
            entity_type="Resource",
            source_chunk_ids=["c1"],
        )
        e3 = KgEntity(
            id="e3",
            knowledge_base_id="kb1",
            name="Flash",
            entity_type="Product",
            source_chunk_ids=["c1"],
        )
        s.add_all([e1, e2, e3])
        s.flush()
        s.add_all([
            KgRelation(
                knowledge_base_id="kb1",
                source_entity_id="e1",
                target_entity_id="e2",
                relation_type="uses",
                weight=8.0,
                source_chunk_id="c1",
            ),
            KgRelation(
                knowledge_base_id="kb1",
                source_entity_id="e2",
                target_entity_id="e3",
                relation_type="reads",
                weight=7.5,
                source_chunk_id="c1",
            ),
        ])
        s.commit()

    app = FastAPI()
    app.include_router(graph_router, prefix="/api")

    def db_override():
        with Session(engine) as s:
            yield s

    current = {"user": User(id="viewer-1", username="v", role=Role.viewer, disabled=False)}
    app.dependency_overrides[get_db] = db_override
    app.dependency_overrides[get_current_user] = lambda: current["user"]
    app.dependency_overrides[get_settings] = lambda: SimpleNamespace(
        kb_default_graph_enabled=False,
        deepseek_api_key="",
    )

    client = TestClient(app)

    # Viewer can read config, overview graph, and search.
    cfg = client.get("/api/knowledge-bases/kb1/graph-config")
    assert cfg.status_code == 200
    assert cfg.json()["graph_enabled"] is False

    overview = client.get("/api/knowledge-bases/kb1/graph")
    assert overview.status_code == 200
    assert overview.json()["stats"] == {"total_entities": 3, "total_relations": 2}

    searched = client.post(
        "/api/knowledge-bases/kb1/graph-search",
        json={"query": "ESP32", "hops": 2, "max_nodes": 10},
    )
    assert searched.status_code == 200
    assert len(searched.json()["entities"]) == 3
    assert len(searched.json()["source_chunks"]) == 1

    trunc = client.post(
        "/api/knowledge-bases/kb1/graph-search",
        json={"query": "ESP32", "hops": 2, "max_nodes": 1},
    )
    assert trunc.status_code == 200
    assert trunc.json()["meta"]["truncated"] is True
    assert "max_nodes" in trunc.json()["meta"]["truncation_reasons"]

    # Viewer cannot mutate config; editor can toggle graph_enabled off -> graph-search returns 409.
    assert (
        client.put(
            "/api/knowledge-bases/kb1/graph-config",
            json={"graph_enabled": False, "entity_types": ["Product"], "graph_hops": 2},
        ).status_code
        == 403
    )
    current["user"] = User(id="editor-1", username="e", role=Role.uploader, disabled=False)
    updated = client.put(
        "/api/knowledge-bases/kb1/graph-config",
        json={"graph_enabled": False, "entity_types": ["Product"], "graph_hops": 2},
    )
    assert updated.status_code == 200
    assert (
        client.post(
            "/api/knowledge-bases/kb1/graph-search", json={"query": "ESP32"}
        ).status_code
        == 409
    )

    # Agent graph_search tool returns enriched citations cleanly.
    with Session(engine) as s:
        tools = {t.name: t for t in build_kb_tools(s, knowledge_base_ids=["kb1"])}
        out = tools["graph_search"].fn(entity="ESP32", hops=2)
        assert len(out["entities"]) == 3
        assert out["citations"][0]["filename"] == "soc.md"

    client.close()
    engine.dispose()
