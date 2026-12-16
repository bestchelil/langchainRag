"""Offline unit tests for backend/scripts/smoke_e2e.py."""

from __future__ import annotations

import json
from io import BytesIO

import pytest

from backend.scripts import smoke_e2e


class _FakeHttpResp:
    def __init__(self, status: int, body: object) -> None:
        self.status = status
        if isinstance(body, (dict, list)):
            self._raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        else:
            self._raw = str(body).encode("utf-8")
        self._buf = BytesIO(self._raw)

    def read(self) -> bytes:
        return self._buf.read()

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> None:
        return None


def test_smoke_e2e_run_smoke_success_and_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str]] = []

    def _fake_urlopen(req, timeout: float = 15.0):
        method = req.get_method()
        url = req.full_url
        calls.append((method, url))
        if url.endswith("/health/live"):
            return _FakeHttpResp(200, {"status": "ok"})
        if url.endswith("/health/ready"):
            return _FakeHttpResp(200, {"status": "ok", "database": "up"})
        if url.endswith("/metrics"):
            return _FakeHttpResp(200, "http_requests_total 1")
        if url.endswith("/api/auth/token"):
            return _FakeHttpResp(200, {"data": {"access_token": "tok-123"}})
        if url.endswith("/health/dependencies"):
            return _FakeHttpResp(200, {"status": "ok", "checks": {"database": "up"}})
        if url.endswith("/api/knowledge-bases") and method == "POST":
            return _FakeHttpResp(201, {"id": "kb-smoke"})
        if "/sources/upload" in url:
            return _FakeHttpResp(201, {"id": "src-smoke", "status": "pending"})
        if url.endswith("/sources/src-smoke") and method == "GET":
            return _FakeHttpResp(200, {"id": "src-smoke", "status": "ready"})
        if "/search-literal" in url:
            return _FakeHttpResp(200, [{"chunk_id": "c1", "content": "FastAPI"}])
        if url.endswith("/graph"):
            return _FakeHttpResp(200, {"entities": [], "relations": []})
        if url.endswith("/wiki/pages"):
            return _FakeHttpResp(200, {"items": [], "total": 0})
        if url.endswith("/connectors") or url.endswith("/channels"):
            return _FakeHttpResp(200, [])
        if url.endswith("/api/chat/sessions") and method == "POST":
            return _FakeHttpResp(201, {"id": "sess-smoke"})
        if url.endswith("/messages") and method == "POST":
            return _FakeHttpResp(
                200, 'event: token\ndata: {"delta":"ok"}\n\nevent: done\ndata: {}\n\n'
            )
        if method == "DELETE":
            return _FakeHttpResp(204, "")
        raise AssertionError(f"Unexpected call: {method} {url}")

    monkeypatch.setattr("urllib.request.urlopen", _fake_urlopen)

    result = smoke_e2e.run_smoke(
        base_url="http://127.0.0.1:8000",
        username="admin",
        password="secret",
        timeout=10,
    )
    assert result["ok"] is True
    assert any(m == "DELETE" and "/sources/src-smoke" in u for m, u in calls)
    assert any(m == "DELETE" and u.endswith("/api/knowledge-bases/kb-smoke") for m, u in calls)


def test_smoke_e2e_include_react_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    session_modes: list[str] = []

    def _fake_urlopen(req, timeout: float = 15.0):
        _ = timeout
        method = req.get_method()
        url = req.full_url
        if url.endswith("/health/live"):
            return _FakeHttpResp(200, {"status": "ok"})
        if url.endswith("/health/ready"):
            return _FakeHttpResp(200, {"status": "ok", "database": "up"})
        if url.endswith("/metrics"):
            return _FakeHttpResp(200, "http_requests_total 1")
        if url.endswith("/api/auth/token"):
            return _FakeHttpResp(200, {"data": {"access_token": "tok-123"}})
        if url.endswith("/health/dependencies"):
            return _FakeHttpResp(200, {"status": "ok", "checks": {"database": "up"}})
        if url.endswith("/api/knowledge-bases") and method == "POST":
            return _FakeHttpResp(201, {"id": "kb-smoke"})
        if "/sources/upload" in url:
            return _FakeHttpResp(201, {"id": "src-smoke", "status": "pending"})
        if url.endswith("/sources/src-smoke") and method == "GET":
            return _FakeHttpResp(200, {"id": "src-smoke", "status": "ready"})
        if "/search-literal" in url:
            return _FakeHttpResp(200, [{"chunk_id": "c1", "content": "FastAPI"}])
        if url.endswith("/graph"):
            return _FakeHttpResp(200, {"entities": [], "relations": []})
        if url.endswith("/wiki/pages"):
            return _FakeHttpResp(200, {"items": [], "total": 0})
        if url.endswith("/connectors") or url.endswith("/channels"):
            return _FakeHttpResp(200, [])
        if url.endswith("/api/chat/sessions") and method == "POST":
            body = json.loads(req.data.decode("utf-8"))
            mode = str(body.get("agent_mode", "rag"))
            session_modes.append(mode)
            return _FakeHttpResp(201, {"id": f"sess-{mode}"})
        if url.endswith("/messages") and method == "POST":
            if "sess-react" in url:
                return _FakeHttpResp(
                    200,
                    'event: tool_call\ndata: {"step":1,"tool":"kb_hybrid_search","args":{}}\n\n'
                    'event: token\ndata: {"delta":"ok"}\n\nevent: done\ndata: {}\n\n',
                )
            return _FakeHttpResp(
                200, 'event: token\ndata: {"delta":"ok"}\n\nevent: done\ndata: {}\n\n'
            )
        if method == "DELETE":
            return _FakeHttpResp(204, "")
        raise AssertionError(f"Unexpected call: {method} {url}")

    monkeypatch.setattr("urllib.request.urlopen", _fake_urlopen)

    result = smoke_e2e.run_smoke(
        base_url="http://127.0.0.1:8000",
        username="admin",
        password="secret",
        timeout=10,
        include_react=True,
    )
    assert result["ok"] is True
    assert session_modes == ["rag", "react"]
    assert any(s["step"] == "react_chat_sse" and s["ok"] for s in result["steps"])
