"""JWT、登录节流与私有读取接口边界，不连接外部依赖。"""

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import jwt
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from backend.app.config import Settings
from backend.app.factory import create_app
from backend.app.rate_limit import limiter
from backend.app.security import create_access_token, get_current_user
from backend.db.models import Role, User
from backend.db.session import get_db


@pytest.fixture
def settings():
    return Settings(
        _env_file=None,
        deepseek_api_key="offline",
        database_url="sqlite://",
        jwt_secret_key="offline-test-secret-with-at-least-32-bytes",
    )


@pytest.fixture
def client(settings):
    with patch("backend.app.factory.get_settings", return_value=settings):
        app = create_app()
    app.dependency_overrides[get_db] = lambda: MagicMock()
    limiter.reset()
    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize("role", list(Role))
def test_all_roles_receive_expiring_tokens(settings, role):
    with patch("backend.app.security.get_settings", return_value=settings):
        token = create_access_token("user-id", role.value)
    payload = jwt.decode(token, settings.jwt_secret_key, algorithms=["HS256"])
    assert payload["sub"] == "user-id"
    assert payload["sub_type"] == "user_id"
    assert 0 < payload["exp"] - datetime.now(UTC).timestamp() <= 30 * 60


@pytest.mark.parametrize(
    "payload",
    [
        {"sub": "tester"},
        {"sub": "tester", "exp": datetime.now(UTC) - timedelta(seconds=1)},
    ],
)
def test_missing_or_expired_token_rejected_before_database(settings, payload):
    session = MagicMock()
    token = jwt.encode(payload, settings.jwt_secret_key, algorithm="HS256")
    with patch("backend.app.security.get_settings", return_value=settings):
        with pytest.raises(HTTPException) as exc:
            get_current_user(token, session)
    assert exc.value.status_code == 401
    session.scalar.assert_not_called()


@pytest.mark.parametrize(
    "url",
    [
        "/api/documents",
        "/api/documents/capabilities",
        "/api/documents/missing",
        "/api/documents/missing/chunks",
        "/api/chunks",
        "/api/chunks/stats",
        "/api/knowledge-bases",
        "/api/knowledge-bases/kb1/sources",
        "/api/knowledge-bases/kb1/search-literal?q=text",
        "/api/knowledge-bases/kb1/sources/source1/chunks",
    ],
)
def test_all_private_reads_require_login(client, url):
    assert client.get(url).status_code == 401


def test_login_is_rate_limited(client):
    with patch("backend.app.api.auth.verify_password", return_value=False):
        for _ in range(5):
            assert (
                client.post("/api/auth/token", data={"username": "a", "password": "b"}).status_code
                == 401
            )
        assert (
            client.post("/api/auth/token", data={"username": "a", "password": "b"}).status_code
            == 429
        )


def test_disabled_user_cannot_login(client):
    session = MagicMock()
    session.scalar.return_value = User(
        username="a", hashed_password="unused", role=Role.admin, disabled=True
    )
    client.app.dependency_overrides[get_db] = lambda: session
    with patch("backend.app.api.auth.verify_password", return_value=True):
        assert (
            client.post("/api/auth/token", data={"username": "a", "password": "b"}).status_code
            == 401
        )


def test_capabilities_are_authenticated_and_match_settings(client, settings):
    client.app.dependency_overrides[get_current_user] = lambda: User(role=Role.viewer)
    with patch("backend.app.api.documents.get_settings", return_value=settings):
        data = client.get("/api/documents/capabilities").json()["data"]
    assert data == {
        "max_upload_size_mb": 20,
        "max_upload_size_bytes": 20 * 1024 * 1024,
        "max_batch_files": 20,
        "allowed_extensions": [".docx", ".pdf", ".txt"],
        "size_unit": "MiB",
    }
