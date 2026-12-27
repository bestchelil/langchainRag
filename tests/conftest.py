"""核心测试夹具：使用隔离 SQLite 内存库与测试 Settings，不依赖外部 MySQL / Milvus / LLM。"""

from __future__ import annotations

import os
from collections.abc import Generator

# 为无 backend/.env 的 CI/干净环境提供默认测试配置，避免未 monkeypatch 的 get_settings() 报错。
os.environ.setdefault("DEEPSEEK_API_KEY", "test-deepseek-key")
os.environ.setdefault("DATABASE_URL", "mysql+pymysql://test:test@127.0.0.1:3306/test_db")
os.environ.setdefault("JWT_SECRET_KEY", "test-jwt-secret-key-at-least-32-chars")

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import backend.db.chat_models  # noqa: F401
import backend.db.connector_models  # noqa: F401
import backend.db.graph_models  # noqa: F401
import backend.db.integration_models  # noqa: F401
import backend.db.job_models  # noqa: F401
import backend.db.knowledge_models  # noqa: F401
import backend.db.models  # noqa: F401
import backend.db.wiki_models  # noqa: F401
from backend.app.config import Settings, get_settings
from backend.app.factory import create_app
from backend.app.security import create_access_token, hash_password
from backend.db.base import Base
from backend.db.models import Role, Tenant, User
from backend.db.session import get_db


def make_test_settings(**overrides) -> Settings:
    defaults = {
        "deepseek_api_key": "test-deepseek-key",
        "database_url": "mysql+pymysql://test:test@127.0.0.1:3306/test_db",
        "jwt_secret_key": "test-jwt-secret-key-at-least-32-chars",
        "debug": True,
        "isolated_milvus_uri": "",
        "isolated_milvus_collection": "",
        "embedding_base_url": "",
        "embedding_api_key": "",
    }
    defaults.update(overrides)
    return Settings(_env_file=None, **defaults)  # type: ignore[call-arg]


@pytest.fixture()
def db_session() -> Generator[Session, None, None]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _enable_sqlite_fk(dbapi_conn, _record) -> None:
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(bind=engine)
    TestingSessionLocal = sessionmaker(bind=engine, expire_on_commit=False)
    with TestingSessionLocal() as session:
        yield session
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


@pytest.fixture()
def client(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> Generator[TestClient, None, None]:
    test_settings = make_test_settings()
    monkeypatch.setattr("backend.app.config.get_settings", lambda: test_settings)
    monkeypatch.setattr("backend.app.factory.get_settings", lambda: test_settings)
    monkeypatch.setattr("backend.app.security.get_settings", lambda: test_settings)
    monkeypatch.setattr("backend.app.core.health.get_engine", lambda: db_session.get_bind())

    app = create_app()

    def _override_get_db() -> Generator[Session, None, None]:
        yield db_session

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_settings] = lambda: test_settings
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture()
def user_factory(db_session: Session):
    def _create(
        username: str,
        *,
        password: str = "secret123",
        role: Role = Role.uploader,
        tenant_id: str | None = None,
        disabled: bool = False,
    ) -> tuple[User, dict[str, str]]:
        user = User(
            username=username,
            hashed_password=hash_password(password),
            role=role,
            tenant_id=tenant_id,
            disabled=disabled,
        )
        db_session.add(user)
        db_session.commit()
        db_session.refresh(user)
        token = create_access_token(user.id, user.role.value)
        return user, {"Authorization": f"Bearer {token}"}

    return _create


@pytest.fixture()
def tenant_factory(db_session: Session):
    def _create(name: str) -> Tenant:
        t = Tenant(name=name, is_active=True)
        db_session.add(t)
        db_session.commit()
        db_session.refresh(t)
        return t

    return _create
