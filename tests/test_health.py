"""健康检查端点测试：不连真实数据库，用假引擎替换就绪探针。"""

import unittest

from fastapi.testclient import TestClient

from backend.app import factory
from backend.app.config import Settings
from backend.app.core import health as health_module
from backend.app.factory import create_app


class _FakeConnection:
    """模拟一次成功的数据库连接（execute 什么都不做）。"""

    def __enter__(self):
        return self

    def __exit__(self, _exc_type, _exc, _tb) -> bool:
        return False

    def execute(self, _stmt: object) -> None:
        pass


class _FakeEngine:
    def connect(self) -> _FakeConnection:
        return _FakeConnection()


class _BrokenEngine:
    def connect(self) -> _FakeConnection:
        raise RuntimeError("db down")


class HealthTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._settings = Settings(
            deepseek_api_key="test-key",
            database_url="sqlite://",
            jwt_secret_key="test-secret",
        )
        # create_app() 会读 factory.get_settings()，这里换成测试配置。
        cls._original_factory_get_settings = factory.get_settings
        factory.get_settings = lambda: cls._settings  # type: ignore[assignment]
        cls._original_get_engine = health_module.get_engine
        cls.app = create_app()
        cls.client = TestClient(cls.app, raise_server_exceptions=False)

    @classmethod
    def tearDownClass(cls) -> None:
        factory.get_settings = cls._original_factory_get_settings  # type: ignore[assignment]
        health_module.get_engine = cls._original_get_engine

    def test_live(self) -> None:
        response = self.client.get("/health/live")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    def test_ready_up(self) -> None:
        health_module.get_engine = lambda: _FakeEngine()  # type: ignore[assignment]
        response = self.client.get("/health/ready")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {"status": "ok", "database": "up"})

    def test_ready_down(self) -> None:
        health_module.get_engine = lambda: _BrokenEngine()  # type: ignore[assignment]
        response = self.client.get("/health/ready")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["database"], "down")


if __name__ == "__main__":
    unittest.main()
