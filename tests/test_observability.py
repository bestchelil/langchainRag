"""Prometheus 指标端点与中间件测试。"""

import unittest

from fastapi.testclient import TestClient

from backend.app import factory
from backend.app.config import Settings
from backend.app.factory import create_app


class ObservabilityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._settings = Settings(
            deepseek_api_key="test-key",
            database_url="sqlite://",
            jwt_secret_key="test-secret",
        )
        cls._original_get_settings = factory.get_settings
        factory.get_settings = lambda: cls._settings  # type: ignore[assignment]
        cls.client = TestClient(create_app(), raise_server_exceptions=False)

    @classmethod
    def tearDownClass(cls) -> None:
        factory.get_settings = cls._original_get_settings  # type: ignore[assignment]

    def test_metrics_endpoint_returns_prometheus_text(self) -> None:
        response = self.client.get("/metrics")
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/plain", response.headers["content-type"])
        self.assertIn("http_requests_total", response.text)

    def test_http_requests_are_counted(self) -> None:
        self.client.get("/health/live")
        response = self.client.get("/metrics")
        self.assertIn('path="/health/live"', response.text)


if __name__ == "__main__":
    unittest.main()
