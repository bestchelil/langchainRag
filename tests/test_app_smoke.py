"""应用启动、健康检查与路由收敛边界冒烟测试。"""

from fastapi.testclient import TestClient


def test_root_and_health_endpoints(client: TestClient) -> None:
    resp = client.get("/")
    assert resp.status_code == 200
    assert resp.json()["docs"] == "/docs"

    live = client.get("/health/live")
    assert live.status_code == 200
    assert live.json() == {"status": "ok"}

    ready = client.get("/health/ready")
    assert ready.status_code in (200, 503)


def test_legacy_and_deferred_routes_removed(client: TestClient) -> None:
    """确认 Phase 0 下线的旧单库与暂缓外围路由均已移除。"""
    removed_paths = [
        ("GET", "/api/documents"),
        ("GET", "/api/chunks/stats"),
        ("POST", "/api/ask"),
        ("GET", "/api/wiki/pages"),
        ("POST", "/api/channels/feishu/webhook"),
    ]
    for method, path in removed_paths:
        res = client.request(method, path)
        assert res.status_code == 404, f"{method} {path} should be 404, got {res.status_code}"
    # Extension-3C MCP 端点默认开关关闭时返回 503
    assert client.post("/api/mcp").status_code == 503
