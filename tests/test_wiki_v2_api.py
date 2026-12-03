"""Milestone 3 backend tests: Wiki migration, two-pass pipeline, folders, retraction, & graph."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Table, create_engine, inspect, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.app.api.wiki import router as wiki_router
from backend.app.config import get_settings
from backend.app.security import get_current_user
from backend.app.services.wiki_ingest import ingest_kb_wiki_two_pass, retract_source_from_wiki
from backend.app.services.wiki_store import WikiShrinkGuardError, edit_page
from backend.db.knowledge_models import (
    KbRole,
    KnowledgeBase,
    KnowledgeBaseMember,
    KnowledgeChunk,
    KnowledgeSource,
)
from backend.db.models import Role, User
from backend.db.session import get_db
from backend.db.wiki_models import WikiFolder, WikiPage, WikiRevision


def test_wiki_v2_migration_upgrade_and_downgrade():
    root = Path(__file__).resolve().parents[1] / "migrations" / "versions"
    paths = [
        root / "e6f7a8b9c0d1_knowledge_base.py",
        root / "d4e5f6a7b8c9_wiki_pages.py",
        root / "c0d1e2f3a4b5_phase3_chat_agent.py",
        root / "d1e2f3a4b5c6_phase4_5_wiki_connectors.py",
        root / "e2f3a4b5c6d7_wiki_folders_and_links.py",
    ]
    engine = create_engine("sqlite://")
    modules = []
    with engine.begin() as conn:
        for idx, path in enumerate(paths):
            spec = importlib.util.spec_from_file_location(f"w_mig_{idx}", path)
            assert spec is not None and spec.loader is not None
            mod: Any = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            mod.op = Operations(MigrationContext.configure(conn))
            mod.upgrade()
            modules.append(mod)

        insp = inspect(conn)
        assert "wiki_folder" in set(insp.get_table_names())
        cols = {c["name"] for c in insp.get_columns("wiki_page")}
        expected_cols = {
            "summary",
            "folder_id",
            "in_links",
            "out_links",
            "source_refs",
            "chunk_refs",
        }
        assert expected_cols.issubset(cols)

        modules[-1].downgrade()
        assert "wiki_folder" not in set(inspect(conn).get_table_names())
    engine.dispose()


@pytest.mark.anyio
async def test_two_pass_wiki_ingest_folders_graph_and_retraction():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    for tbl in (
        KnowledgeBase.__table__,
        KnowledgeBaseMember.__table__,
        KnowledgeSource.__table__,
        KnowledgeChunk.__table__,
        WikiFolder.__table__,
        WikiPage.__table__,
        WikiRevision.__table__,
    ):
        cast(Table, tbl).create(engine)

    with Session(engine) as s:
        s.add(KnowledgeBase(id="kb1", name="KB1", created_by="owner-1"))
        s.add(KnowledgeBaseMember(knowledge_base_id="kb1", user_id="viewer-1", role=KbRole.viewer))
        s.add(KnowledgeBaseMember(knowledge_base_id="kb1", user_id="editor-1", role=KbRole.editor))
        s.add_all([
            KnowledgeSource(
                id="s1",
                knowledge_base_id="kb1",
                filename="guide1.md",
                source_sha256="a" * 64,
                artifact_path="a",
                status="ready",
            ),
            KnowledgeSource(
                id="s2",
                knowledge_base_id="kb1",
                filename="guide2.md",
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
                content="Redis handles fast session caching.",
                locators=[],
                chunk_role="child",
            ),
            KnowledgeChunk(
                id="c2",
                source_id="s2",
                sequence=0,
                start_offset=0,
                end_offset=30,
                content="FastAPI connects to Redis cache.",
                locators=[],
                chunk_role="child",
            ),
        ])
        s.commit()

        async def fake_llm(prompt: str) -> str:
            if "lightweight JSON candidate skeleton" in prompt:
                if "Redis handles fast session" in prompt:
                    return json.dumps({
                        "entities": [
                            {
                                "name": "Redis",
                                "slug": "entity/redis",
                                "aliases": ["Redis Cache"],
                                "description": "In-memory cache store.",
                                "details": "Stores sessions.",
                            }
                        ],
                        "concepts": [],
                    })
                return json.dumps({
                    "entities": [
                        {
                            "name": "FastAPI",
                            "slug": "entity/fastapi",
                            "aliases": [],
                            "description": "Python API framework.",
                            "details": "Uses Redis.",
                        }
                    ],
                    "concepts": [],
                })
            if "precise citation system" in prompt:
                if "entity/redis" in prompt:
                    return json.dumps({"citations": {"entity/redis": ["c000"]}, "new_slugs": []})
                return json.dumps({"citations": {"entity/fastapi": ["c000"]}, "new_slugs": []})
            if "summary page for the document" in prompt:
                if "Redis handles" in prompt:
                    return (
                        "SUMMARY: Guide on Redis sessions.\n"
                        "## Overview\nUses [[entity/redis|Redis]]."
                    )
                return (
                    "SUMMARY: Guide on FastAPI.\n"
                    "## Overview\nConnects [[entity/fastapi|FastAPI]]."
                )
            if "navigation directory" in prompt:
                return json.dumps({
                    "assignments": [
                        {"slug": "entity/redis", "path": ["Infrastructure", "Storage"]},
                        {"slug": "entity/fastapi", "path": ["Backend"]},
                    ]
                })
            if 'page "Redis"' in prompt:
                return "SUMMARY: In-memory cache.\n# Redis\n\nRedis handles fast caching [c000]."
            return (
                "SUMMARY: Python web framework.\n# FastAPI\n\n"
                "FastAPI integrates with Redis [c000]."
            )

        summary = await ingest_kb_wiki_two_pass(s, knowledge_base_id="kb1", invoke_fn=fake_llm)
        s.commit()
        assert summary.summary_pages == 2
        assert summary.created_pages == 2
        assert summary.folders_assigned == 2

        redis_page = s.scalar(select(WikiPage).where(WikiPage.slug == "entity/redis"))
        assert redis_page is not None
        assert "[c000]" not in redis_page.content
        assert redis_page.chunk_refs == ["c1"]
        assert redis_page.category_path == ["Infrastructure", "Storage"]

        index_page = s.scalar(select(WikiPage).where(WikiPage.slug == "index"))
        assert index_page is not None
        assert "[[entity/redis|Redis]]" in index_page.content

        # Table shrink guard blocks machine rewrites dropping >50% of table rows.
        tbl_md = "# Table\n| A | B |\n| - | - |\n| 1 | 2 |\n| 3 | 4 |\n| 5 | 6 |\n| 7 | 8 |\n"
        edit_page(
            s,
            page_id=redis_page.id,
            knowledge_base_id="kb1",
            expected_version=redis_page.version,
            title=redis_page.title,
            content=tbl_md,
            is_human=True,
        )
        s.flush()
        with pytest.raises(WikiShrinkGuardError):
            edit_page(
                s,
                page_id=redis_page.id,
                knowledge_base_id="kb1",
                expected_version=redis_page.version,
                title=redis_page.title,
                content="# Table\n| A | B |\n| - | - |\n| 1 | 2 |\n",
                is_human=False,
            )
        s.commit()

    app = FastAPI()
    app.include_router(wiki_router, prefix="/api")

    def get_db_override():
        with Session(engine) as s:
            yield s

    current = {"user": User(id="viewer-1", username="v", role=Role.viewer, disabled=False)}
    app.dependency_overrides[get_db] = get_db_override
    app.dependency_overrides[get_current_user] = lambda: current["user"]
    app.dependency_overrides[get_settings] = lambda: SimpleNamespace(deepseek_api_key="")

    client = TestClient(app)

    # Overview graph includes summary -> entity provenance + cross links.
    g_over = client.get("/api/knowledge-bases/kb1/wiki/graph", params={"mode": "overview"})
    assert g_over.status_code == 200
    data = g_over.json()
    assert len(data["nodes"]) >= 4
    assert any(e["kind"] == "source" for e in data["edges"])

    g_ego = client.get(
        "/api/knowledge-bases/kb1/wiki/graph",
        params={"mode": "ego", "center": "entity/fastapi", "depth": 1},
    )
    assert g_ego.status_code == 200
    assert any(n["slug"] == "entity/fastapi" for n in g_ego.json()["nodes"])

    # Viewer can read page by slug with grounded evidence_chunks & health lint, cannot mutate.
    detail = client.get(
        "/api/knowledge-bases/kb1/wiki/pages/by-slug", params={"slug": "entity/redis"}
    )
    assert detail.status_code == 200
    assert detail.json()["evidence_chunks"][0]["filename"] == "guide1.md"
    assert client.post("/api/knowledge-bases/kb1/wiki/lint/fix").status_code == 403

    health = client.get("/api/knowledge-bases/kb1/wiki/lint")
    assert health.status_code == 200
    assert 0 <= health.json()["health_score"] <= 100

    # Editor can manage folders, move pages, create/edit/publish/diff/rollback pages, and delete.
    current["user"] = User(id="editor-1", username="e", role=Role.viewer, disabled=False)
    created_folder = client.post(
        "/api/knowledge-bases/kb1/wiki/folders",
        json={"path_labels": ["Backend", "Web"]},
    )
    assert created_folder.status_code == 201
    folder_id = created_folder.json()["id"]

    moved = client.put(
        "/api/knowledge-bases/kb1/wiki/move-page",
        json={"slug": "entity/fastapi", "folder_id": folder_id},
    )
    assert moved.status_code == 200
    assert moved.json()["category_path"] == ["Backend", "Web"]

    created_page = client.post(
        "/api/knowledge-bases/kb1/wiki/pages",
        json={
            "title": "Architecture",
            "slug": "concept/arch",
            "page_type": "concept",
            "summary": "System notes",
            "content": "# Architecture\nUses [[entity/fastapi|FastAPI]].",
            "folder_id": folder_id,
        },
    )
    assert created_page.status_code == 201
    arch_id = created_page.json()["id"]

    updated_arch = client.put(
        f"/api/knowledge-bases/kb1/wiki/pages/{arch_id}",
        json={
            "expected_version": 1,
            "title": "Architecture v2",
            "summary": "Updated notes",
            "content": "# Architecture\nUses [[entity/fastapi|FastAPI]] and caching.",
        },
    )
    assert updated_arch.status_code == 200
    assert updated_arch.json()["version"] == 2

    revs = client.get(f"/api/knowledge-bases/kb1/wiki/pages/{arch_id}/revisions")
    assert revs.status_code == 200
    assert [r["version"] for r in revs.json()] == [2, 1]

    diff_res = client.get(
        f"/api/knowledge-bases/kb1/wiki/pages/{arch_id}/diff",
        params={"from_version": 1, "to_version": 2},
    )
    assert diff_res.status_code == 200
    assert "and caching" in diff_res.json()["diff"]

    pub = client.post(
        f"/api/knowledge-bases/kb1/wiki/pages/{arch_id}/publish",
        json={"expected_version": 2},
    )
    assert pub.status_code == 200
    assert pub.json()["status"] == "published"
    assert pub.json()["published_version"] == 2

    rb = client.post(
        f"/api/knowledge-bases/kb1/wiki/pages/{arch_id}/rollback",
        json={"expected_version": 2, "target_version": 1},
    )
    assert rb.status_code == 200
    assert rb.json()["version"] == 3
    assert "and caching" not in rb.json()["content"]

    del_page = client.delete(f"/api/knowledge-bases/kb1/wiki/pages/{arch_id}")
    assert del_page.status_code == 200
    assert del_page.json()["deleted"] is True

    # Confirm explicit LLM cost consent is enforced on POST /wiki/ingest.
    bad_ingest = client.post(
        "/api/knowledge-bases/kb1/wiki/ingest",
        json={"confirm_model_costs": False},
    )
    assert bad_ingest.status_code == 422

    # Retracting source s1 removes summary/s1 and leaves human-edited entity/redis uncorrupted.
    with Session(engine) as s:
        ret = retract_source_from_wiki(s, knowledge_base_id="kb1", source_id="s1")
        s.commit()
        assert ret["deleted_pages"] >= 1
        assert s.scalar(select(WikiPage).where(WikiPage.slug == "summary/s1")) is None
        kept_redis = s.scalar(select(WikiPage).where(WikiPage.slug == "entity/redis"))
        assert kept_redis is not None
        assert kept_redis.human_edited is True

    client.close()
    engine.dispose()


def test_wiki_ingest_http_endpoint(monkeypatch: pytest.MonkeyPatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    for tbl in (
        KnowledgeBase.__table__,
        KnowledgeBaseMember.__table__,
        KnowledgeSource.__table__,
        KnowledgeChunk.__table__,
        WikiFolder.__table__,
        WikiPage.__table__,
        WikiRevision.__table__,
    ):
        cast(Table, tbl).create(engine)

    with Session(engine) as s:
        s.add(KnowledgeBase(id="kb1", name="KB1", created_by="owner-1"))
        s.add(KnowledgeBaseMember(knowledge_base_id="kb1", user_id="editor-1", role=KbRole.editor))
        s.add(
            KnowledgeSource(
                id="s1",
                knowledge_base_id="kb1",
                filename="notes.md",
                source_sha256="c" * 64,
                artifact_path="c",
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
                content="SQLite powers local tests.",
                locators=[],
                chunk_role="child",
            )
        )
        s.commit()

    async def fake_invoke_text(_model, prompt: str):
        if "lightweight JSON candidate skeleton" in prompt:
            text = json.dumps({
                "entities": [
                    {
                        "name": "SQLite",
                        "slug": "entity/sqlite",
                        "aliases": [],
                        "description": "Embedded SQL engine.",
                        "details": "Powers tests.",
                    }
                ],
                "concepts": [],
            })
        elif "precise citation system" in prompt:
            text = json.dumps({"citations": {"entity/sqlite": ["c000"]}, "new_slugs": []})
        elif "summary page for the document" in prompt:
            text = "SUMMARY: Test notes.\n## Summary\nUses [[entity/sqlite|SQLite]]."
        elif "navigation directory" in prompt:
            text = json.dumps({"assignments": [{"slug": "entity/sqlite", "path": ["Database"]}]})
        else:
            text = "SUMMARY: Embedded DB.\n# SQLite\n\nLocal DB [c000]."
        return text, None

    monkeypatch.setattr("backend.app.api.wiki.create_model", lambda **_kw: object())
    monkeypatch.setattr("backend.app.api.wiki.invoke_text", fake_invoke_text)

    app = FastAPI()
    app.include_router(wiki_router, prefix="/api")

    def get_db_override():
        with Session(engine) as s:
            yield s

    app.dependency_overrides[get_db] = get_db_override
    app.dependency_overrides[get_current_user] = lambda: User(
        id="editor-1", username="e", role=Role.viewer, disabled=False
    )
    app.dependency_overrides[get_settings] = lambda: SimpleNamespace(deepseek_api_key="sk-test")

    client = TestClient(app)
    res = client.post(
        "/api/knowledge-bases/kb1/wiki/ingest",
        json={"granularity": "focused", "language": "zh-CN", "confirm_model_costs": True},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["summary_pages"] == 1
    assert body["created_pages"] == 1
    assert body["folders_assigned"] == 1
    client.close()
    engine.dispose()
