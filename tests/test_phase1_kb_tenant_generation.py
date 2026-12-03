"""Phase 1 tests: Tenant isolation, KB member RBAC, Milvus generation, and Alembic migration."""

import importlib.util
from pathlib import Path
from typing import Annotated

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.app.security import get_current_user, require_kb_role
from backend.app.services.isolated_milvus import IsolatedMilvusBackend, IsolatedMilvusError
from backend.db.knowledge_models import KbRole, KnowledgeBase, KnowledgeBaseMember
from backend.db.models import Role, Tenant, User
from backend.db.session import get_db


def test_phase1_migration_upgrade_and_downgrade():
    root = Path(__file__).resolve().parents[1] / "migrations" / "versions"
    paths = [
        root / "e6f7a8b9c0d1_knowledge_base.py",
        root / "f7a8b9c0d1e2_knowledge_chunk.py",
        root / "a8b9c0d1e2f3_phase1_kb_tenant_generation.py",
    ]
    engine = create_engine("sqlite://")
    modules = []
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE user (id VARCHAR(36) PRIMARY KEY, username VARCHAR(50) NOT NULL)"
        )
        for idx, path in enumerate(paths):
            spec = importlib.util.spec_from_file_location(f"mig_{idx}", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            mod.op = Operations(MigrationContext.configure(conn))
            mod.upgrade()
            modules.append(mod)

        insp = inspect(conn)
        tables = set(insp.get_table_names())
        assert "tenant" in tables
        assert "knowledge_base_member" in tables
        kb_cols = {c["name"] for c in insp.get_columns("knowledge_base")}
        expected = {
            "tenant_id",
            "embedding_model_id",
            "active_generation",
            "chunk_config",
            "retrieval_config",
        }
        assert expected.issubset(kb_cols)

        modules[-1].downgrade()
        insp_after = inspect(conn)
        assert "tenant" not in set(insp_after.get_table_names())
        assert "knowledge_base_member" not in set(insp_after.get_table_names())
    engine.dispose()


def test_require_kb_role_enforces_tenant_and_membership():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Tenant.__table__.create(engine)
    User.__table__.create(engine)
    KnowledgeBase.__table__.create(engine)
    KnowledgeBaseMember.__table__.create(engine)

    with Session(engine) as s:
        s.add_all([
            KnowledgeBase(id="kb-t1", name="KB1", created_by="u1", tenant_id="t1"),
            KnowledgeBase(id="kb-t2", name="KB2", created_by="u2", tenant_id="t2"),
            KnowledgeBaseMember(knowledge_base_id="kb-t1", user_id="u-viewer", role=KbRole.viewer),
            KnowledgeBaseMember(knowledge_base_id="kb-t1", user_id="u-editor", role=KbRole.editor),
        ])
        s.commit()

    app = FastAPI()
    read_dep = Annotated[
        User, Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer))
    ]
    write_dep = Annotated[User, Depends(require_kb_role(KbRole.owner, KbRole.editor))]

    @app.get("/kb/{knowledge_base_id}/read")
    def read_ep(knowledge_base_id: str, user: read_dep):
        return {"user": user.id}

    @app.post("/kb/{knowledge_base_id}/write")
    def write_ep(knowledge_base_id: str, user: write_dep):
        return {"user": user.id}

    def get_session():
        with Session(engine) as s:
            yield s

    app.dependency_overrides[get_db] = get_session

    def _u(uid: str, name: str, role: Role) -> User:
        return User(id=uid, username=name, role=role, tenant_id="t1", disabled=False)

    current = {"user": _u("u-viewer", "v", Role.viewer)}
    app.dependency_overrides[get_current_user] = lambda: current["user"]
    client = TestClient(app)

    assert client.get("/kb/kb-t1/read").status_code == 200
    assert client.post("/kb/kb-t1/write").status_code == 403
    assert client.get("/kb/kb-t2/read").status_code == 403  # cross-tenant

    current["user"] = _u("u-editor", "e", Role.uploader)
    assert client.post("/kb/kb-t1/write").status_code == 200

    current["user"] = _u("u-other", "o", Role.uploader)
    assert client.get("/kb/kb-t1/read").status_code == 403  # non-member

    current["user"] = _u("u-admin", "a", Role.admin)
    assert client.post("/kb/kb-t1/write").status_code == 200
    assert client.get("/kb/kb-t2/read").status_code == 403  # admin still blocked cross-tenant

    client.close()
    engine.dispose()


def test_isolated_milvus_generation_filter_and_cleanup(monkeypatch):
    class Client:
        def __init__(self, **kwargs):
            self.deleted = []
            self.upserted = []
            self.search_kwargs = None

        def has_collection(self, name):
            return True

        def upsert(self, collection_name, data):
            self.upserted.extend(data)

        def flush(self, collection_name):
            pass

        def search(self, **kwargs):
            self.search_kwargs = kwargs
            return [[]]

        def delete(self, collection_name, filter):
            self.deleted.append((collection_name, filter))

    client = Client()
    monkeypatch.setattr(
        "backend.app.services.isolated_milvus.MilvusClient", lambda **kwargs: client
    )
    backend = IsolatedMilvusBackend(uri="http://test", collection_name="isolated", dimension=3)

    backend.upsert(records=[{
        "id": "r1",
        "knowledge_base_id": "kb1",
        "embedding_model_id": "m1",
        "generation": 2,
        "source_id": "s1",
        "chunk_id": "c1",
        "content": "hello",
        "vector": [1.0, 0.0, 0.0],
    }])
    assert client.upserted[0]["generation"] == 2

    backend.search(
        vector=[1.0, 0.0, 0.0],
        top_k=3,
        filters={"knowledge_base_id": "kb1", "embedding_model_id": "m1", "generation": 2},
    )
    assert "generation == 2" in client.search_kwargs["filter"]

    with pytest.raises(IsolatedMilvusError):
        backend.search(
            vector=[1.0, 0.0, 0.0],
            top_k=3,
            filters={"knowledge_base_id": "kb1", "embedding_model_id": "m1", "generation": 0},
        )

    backend.delete_stale_generations(knowledge_base_id="kb1", keep_generation=2)
    assert client.deleted == [("isolated", 'knowledge_base_id == "kb1" and generation != 2')]
