"""私有分块接口的依赖故障不泄漏内部连接信息。"""

from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from backend.app.config import Settings
from backend.app.factory import create_app
from backend.app.rate_limit import limiter
from backend.app.security import get_current_user
from backend.db.models import Role, User
from backend.db.session import get_db


@pytest.mark.parametrize(
    "url,target",
    [
        ("/api/chunks", "list_chunks"),
        ("/api/chunks/stats", "count_chunks"),
    ],
)
def test_vector_failure_is_safe(url, target):
    settings = Settings(
        _env_file=None,
        deepseek_api_key="offline",
        database_url="sqlite://",
        jwt_secret_key="offline-test-secret-with-at-least-32-bytes",
    )
    with patch("backend.app.factory.get_settings", return_value=settings):
        app = create_app()
    app.dependency_overrides[get_current_user] = lambda: User(role=Role.viewer)
    app.dependency_overrides[get_db] = lambda: MagicMock()
    limiter.reset()
    with (
        patch("backend.app.api.chunks.get_settings", return_value=settings),
        patch(
            f"backend.app.api.chunks.{target}",
            side_effect=RuntimeError("password=secret host=internal"),
        ),
    ):
        response = TestClient(app).get(url)
    assert response.status_code == 502
    assert response.json()["message"] == "CHUNKS_UNAVAILABLE"
    assert "password" not in response.text
    assert "internal" not in response.text
