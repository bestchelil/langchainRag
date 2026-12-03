"""Phase 4 & 5 tests: Wiki lifecycle, Connectors incremental sync, IM Channels, Telemetry."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace

from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.app.api.channels import router as channels_router
from backend.app.api.chat import get_agent_model_fn
from backend.app.api.connectors import router as connectors_router
from backend.app.api.wiki_pages import router as wiki_router
from backend.app.core.telemetry import setup_telemetry
from backend.app.security import get_current_user
from backend.app.services.wiki_store import diff_revisions, edit_page, publish_page, rollback_page
from backend.db.connector_models import DataSourceConnector, SyncJob
from backend.db.knowledge_models import (
    KbRole,
    KnowledgeBase,
    KnowledgeBaseMember,
    KnowledgeChunk,
    KnowledgeSource,
)
from backend.db.models import Role, User
from backend.db.session import get_db
from backend.db.wiki_models import WikiPage, WikiRevision


def test_phase4_5_migration_upgrade_and_downgrade():
    root = Path(__file__).resolve().parents[1] / "migrations" / "versions"
    paths = [
        root / "e6f7a8b9c0d1_knowledge_base.py",
        root / "d4e5f6a7b8c9_wiki_pages.py",
        root / "d1e2f3a4b5c6_phase4_5_wiki_connectors.py",
    ]
    engine = create_engine("sqlite://")
    modules = []
    with engine.begin() as conn:
        for idx, path in enumerate(paths):
            spec = importlib.util.spec_from_file_location(f"p45_mig_{idx}", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            mod.op = Operations(MigrationContext.configure(conn))
            mod.upgrade()
            modules.append(mod)

        insp = inspect(conn)
        tables = set(insp.get_table_names())
        assert {"data_source_connector", "sync_job"}.issubset(tables)
        wiki_cols = {c["name"] for c in insp.get_columns("wiki_page")}
        assert {"status", "published_version", "human_edited"}.issubset(wiki_cols)

        modules[-1].downgrade()
        tables_after = set(inspect(conn).get_table_names())
        assert "data_source_connector" not in tables_after
        assert "sync_job" not in tables_after
    engine.dispose()


def test_wiki_publish_human_protection_diff_and_rollback():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    KnowledgeBase.__table__.create(engine)
    KnowledgeSource.__table__.create(engine)
    KnowledgeChunk.__table__.create(engine)
    WikiPage.__table__.create(engine)
    WikiRevision.__table__.create(engine)

    with Session(engine) as s:
        s.add(KnowledgeBase(id="kb1", name="KB1", created_by="admin"))
        s.add(
            KnowledgeSource(
                id="s1",
                knowledge_base_id="kb1",
                filename="a.md",
                source_sha256="a" * 64,
                artifact_path="p",
            )
        )
        s.add(
            KnowledgeChunk(
                id="c1",
                source_id="s1",
                sequence=0,
                start_offset=0,
                end_offset=5,
                content="hello",
                locators=[],
            )
        )
        s.add(
            WikiPage(
                id="p1",
                knowledge_base_id="kb1",
                slug="intro",
                title="Intro",
                page_type="concept",
                content="v1 body",
                version=1,
                evidence_refs=[{"chunk_id": "c1", "document_id": "s1"}],
            )
        )
        s.commit()

        # Human edit -> publish -> auto-update marks pending_review without overwriting published_v
        p = edit_page(
            s,
            page_id="p1",
            knowledge_base_id="kb1",
            expected_version=1,
            title="Intro",
            content="v2 human body",
            is_human=True,
        )
        assert p.human_edited is True
        p = publish_page(s, page_id="p1", knowledge_base_id="kb1", expected_version=2)
        assert p.status == "published"
        assert p.published_version == 2

        p_auto = edit_page(
            s,
            page_id="p1",
            knowledge_base_id="kb1",
            expected_version=2,
            title="Intro",
            content="v3 auto body",
            is_human=False,
        )
        assert p_auto.status == "pending_review"
        assert p_auto.published_version == 2

        diff = diff_revisions(
            s, page_id="p1", knowledge_base_id="kb1", from_version=2, to_version=3
        )
        assert "-v2 human body" in diff["diff"]
        assert "+v3 auto body" in diff["diff"]

        p_back = rollback_page(
            s,
            page_id="p1",
            knowledge_base_id="kb1",
            target_version=2,
            expected_version=3,
        )
        assert p_back.content == "v2 human body"
        assert p_back.version == 4
        s.commit()

    app = FastAPI()
    app.include_router(wiki_router, prefix="/api")

    def get_session():
        with Session(engine) as s:
            yield s

    app.dependency_overrides[get_db] = get_session
    app.dependency_overrides[get_current_user] = lambda: User(
        id="admin-1", username="admin", role=Role.admin, disabled=False
    )
    client = TestClient(app)

    pub_resp = client.post(
        "/api/knowledge-bases/kb1/wiki-pages/p1/publish",
        json={"expected_version": 4},
    )
    assert pub_resp.status_code == 200
    assert pub_resp.json()["published_version"] == 4

    diff_resp = client.get(
        "/api/knowledge-bases/kb1/wiki-pages/p1/diff",
        params={"from_version": 1, "to_version": 4},
    )
    assert diff_resp.status_code == 200
    assert "-v1 body" in diff_resp.json()["diff"]

    client.close()
    engine.dispose()


def test_connectors_incremental_sync_and_channels_and_telemetry(tmp_path):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    KnowledgeBase.__table__.create(engine)
    KnowledgeBaseMember.__table__.create(engine)
    KnowledgeSource.__table__.create(engine)
    KnowledgeChunk.__table__.create(engine)
    DataSourceConnector.__table__.create(engine)
    SyncJob.__table__.create(engine)

    with Session(engine) as s:
        s.add(KnowledgeBase(id="kb1", name="KB1", created_by="u1"))
        s.add(KnowledgeBaseMember(knowledge_base_id="kb1", user_id="u1", role=KbRole.owner))
        s.commit()

    sync_dir = tmp_path / "docs"
    sync_dir.mkdir()
    doc_a = sync_dir / "a.md"
    doc_a.write_text("alpha v1", encoding="utf-8")

    app = FastAPI()
    app.include_router(connectors_router, prefix="/api")
    app.include_router(channels_router, prefix="/api")

    def get_session():
        with Session(engine) as s:
            yield s

    app.dependency_overrides[get_db] = get_session
    app.dependency_overrides[get_current_user] = lambda: User(
        id="u1", username="u1", role=Role.uploader, disabled=False
    )
    app.dependency_overrides[get_agent_model_fn] = lambda: (lambda _msgs: "Channel answer")

    client = TestClient(app)

    c_resp = client.post(
        "/api/knowledge-bases/kb1/connectors",
        json={"connector_type": "local_dir", "name": "Local", "config": {"path": str(sync_dir)}},
    )
    assert c_resp.status_code == 201
    cid = c_resp.json()["id"]

    # First sync: 1 added
    s1 = client.post(f"/api/knowledge-bases/kb1/connectors/{cid}/sync").json()
    assert s1["status"] == "success"
    assert s1["added_count"] == 1

    # Second sync unchanged: 0 changes
    s2 = client.post(f"/api/knowledge-bases/kb1/connectors/{cid}/sync").json()
    assert (s2["added_count"], s2["updated_count"], s2["deleted_count"]) == (0, 0, 0)

    # Update file and sync: 1 updated
    doc_a.write_text("alpha v2", encoding="utf-8")
    s3 = client.post(f"/api/knowledge-bases/kb1/connectors/{cid}/sync").json()
    assert s3["updated_count"] == 1

    # Delete file and sync: 1 deleted
    doc_a.unlink()
    s4 = client.post(f"/api/knowledge-bases/kb1/connectors/{cid}/sync").json()
    assert s4["deleted_count"] == 1
    with Session(engine) as s:
        src = s.scalar(select(KnowledgeSource).where(KnowledgeSource.connector_id == cid))
        assert src.status == "deleted"

    # IM Channels
    assert client.post("/api/channels/feishu/webhook", json={"challenge": "xyz"}).json() == {
        "challenge": "xyz"
    }
    wecom = client.post(
        "/api/channels/wecom/webhook",
        json={"knowledge_base_id": "kb1", "text": "hello"},
    )
    assert wecom.status_code == 200
    assert wecom.json()["answer"] == "Channel answer"

    # Telemetry off by default
    assert setup_telemetry(app, SimpleNamespace(otel_enabled=False)) is False

    client.close()
    engine.dispose()
