"""Tests for minimal WeKnora frontend-alignment closure endpoints."""

from __future__ import annotations

from types import SimpleNamespace
from typing import cast

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Table, create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.app.api.auth import router as auth_router
from backend.app.api.chat import router as chat_router
from backend.app.api.connectors import router as connectors_router
from backend.app.api.knowledge_bases import router as kb_router
from backend.app.config import get_settings
from backend.app.security import get_current_user
from backend.db.chat_models import ChatMessage, ChatSession
from backend.db.connector_models import DataSourceConnector, SyncJob
from backend.db.graph_models import KgEntity, KgRelation
from backend.db.knowledge_models import (
    KnowledgeBase,
    KnowledgeBaseMember,
    KnowledgeChunk,
    KnowledgeSource,
)
from backend.db.models import Role, User
from backend.db.session import get_db
from backend.db.wiki_models import WikiFolder, WikiPage, WikiRevision


def _setup_app():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    for tbl in (
        User.__table__,
        KnowledgeBase.__table__,
        KnowledgeBaseMember.__table__,
        KnowledgeSource.__table__,
        KnowledgeChunk.__table__,
        WikiFolder.__table__,
        WikiPage.__table__,
        WikiRevision.__table__,
        DataSourceConnector.__table__,
        SyncJob.__table__,
        KgEntity.__table__,
        KgRelation.__table__,
        ChatSession.__table__,
        ChatMessage.__table__,
    ):
        cast(Table, tbl).create(engine)

    user = User(id="u1", username="alice", hashed_password="x", role=Role.admin, tenant_id="t1")
    with Session(engine) as s:
        s.add(user)
        s.commit()

    app = FastAPI()
    app.include_router(auth_router, prefix="/api")
    app.include_router(kb_router, prefix="/api")
    app.include_router(chat_router, prefix="/api")
    app.include_router(connectors_router, prefix="/api")

    def _get_db():
        with Session(engine) as s:
            yield s

    app.dependency_overrides[get_db] = _get_db
    app.dependency_overrides[get_current_user] = lambda: User(
        id="u1",
        username="alice",
        hashed_password="x",
        role=Role.admin,
        tenant_id="t1",
        disabled=False,
    )
    app.dependency_overrides[get_settings] = lambda: SimpleNamespace(
        embedding_base_url="",
        embedding_api_key="",
        embedding_model="model",
        embedding_dim=3,
        isolated_milvus_uri="",
        isolated_milvus_collection="",
    )
    return TestClient(app), engine


def test_auth_me_kb_crud_members_chat_and_connector_closure():
    client, engine = _setup_app()
    try:
        # 1. /api/auth/me
        me = client.get("/api/auth/me")
        assert me.status_code == 200
        assert me.json()["data"]["user"]["username"] == "alice"
        assert me.json()["data"]["user"]["role"] == "admin"

        # 2. KB create -> detail -> patch -> members list -> delete
        created = client.post(
            "/api/knowledge-bases",
            json={"name": "初始库", "description": "desc"},
        )
        assert created.status_code == 201
        kb_id = created.json()["id"]

        detail = client.get(f"/api/knowledge-bases/{kb_id}")
        assert detail.status_code == 200
        assert detail.json()["name"] == "初始库"
        assert detail.json()["description"] == "desc"
        assert detail.json()["source_count"] == 0

        patched = client.patch(
            f"/api/knowledge-bases/{kb_id}",
            json={"name": "新名称", "description": "新描述"},
        )
        assert patched.status_code == 200
        assert patched.json()["name"] == "新名称"
        assert patched.json()["description"] == "新描述"

        members = client.get(f"/api/knowledge-bases/{kb_id}/members")
        assert members.status_code == 200
        assert members.json()[0]["username"] == "alice"
        assert members.json()[0]["role"] == "owner"

        # 3. Connector jobs & delete
        conn = client.post(
            f"/api/knowledge-bases/{kb_id}/connectors",
            json={"connector_type": "local_dir", "name": "本地目录", "config": {"path": "/tmp"}},
        )
        assert conn.status_code == 201
        cid = conn.json()["id"]
        assert client.get(f"/api/knowledge-bases/{kb_id}/connectors/{cid}/jobs").json() == []
        assert client.delete(f"/api/knowledge-bases/{kb_id}/connectors/{cid}").status_code == 204

        # 4. Chat session rename & delete
        sess = client.post(
            "/api/chat/sessions",
            json={"title": "会话1", "knowledge_base_ids": [kb_id], "agent_mode": "react"},
        )
        assert sess.status_code == 201
        sid = sess.json()["id"]
        assert "created_at" in sess.json()

        renamed = client.patch(f"/api/chat/sessions/{sid}", json={"title": "新标题"})
        assert renamed.status_code == 200
        assert renamed.json()["title"] == "新标题"

        assert client.delete(f"/api/chat/sessions/{sid}").status_code == 204
        assert client.get(f"/api/chat/sessions/{sid}/messages").status_code == 404

        # 5. Delete KB
        assert client.delete(f"/api/knowledge-bases/{kb_id}").status_code == 204
        assert client.get(f"/api/knowledge-bases/{kb_id}").status_code == 404
    finally:
        client.close()
        engine.dispose()
