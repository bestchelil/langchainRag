"""收尾加固专项单测：AES-256-GCM enc:v2 加密兼容旧版 enc:v1、Redis 防重放、route 模板指标。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets

import pytest

from backend.app.services.channels import ChannelAuthError, RedisReplayProtector, ReplayProtector
from backend.app.services.connectors.crypto import (
    ConnectorCryptoError,
    _derive_keys_v1,
    _keystream,
    _xor_bytes,
    decrypt_secrets,
    encrypt_secrets,
)
from tests.conftest import make_test_settings


def test_crypto_v2_aesgcm_roundtrip_tamper_and_v1_compat() -> None:
    settings = make_test_settings(connector_secret_key="test-master-key-32bytes")
    original = {"api_key": "sk-secret-123", "nested": {"token": "abc"}}
    enc = encrypt_secrets(original, settings=settings)
    assert enc is not None and enc.startswith("enc:v2:")
    assert decrypt_secrets(enc, settings=settings) == original

    # 篡改密文会导致认证标签校验失败
    raw = bytearray(base64.urlsafe_b64decode(enc[len("enc:v2:") :]))
    raw[-1] ^= 0xFF
    tampered = "enc:v2:" + base64.urlsafe_b64encode(bytes(raw)).decode("ascii")
    with pytest.raises(ConnectorCryptoError):
        decrypt_secrets(tampered, settings=settings)

    # 旧版 enc:v1 令牌仍可正常解密
    plaintext = json.dumps({"legacy": "val"}, separators=(",", ":")).encode("utf-8")
    enc_key, mac_key = _derive_keys_v1(settings)
    nonce = secrets.token_bytes(16)
    ct = _xor_bytes(plaintext, _keystream(enc_key, nonce, len(plaintext)))
    mac = hmac.new(mac_key, b"enc:v1:" + nonce + ct, hashlib.sha256).digest()
    legacy_token = "enc:v1:" + base64.urlsafe_b64encode(nonce + mac + ct).decode("ascii")
    assert decrypt_secrets(legacy_token, settings=settings) == {"legacy": "val"}


def test_redis_replay_protector_and_fallback() -> None:
    class _FakeRedis:
        def __init__(self) -> None:
            self.keys: dict[str, tuple[str, int]] = {}

        def set(self, key: str, value: str, *, nx: bool = False, ex: int = 0) -> bool:
            if nx and key in self.keys:
                return False
            self.keys[key] = (value, ex)
            return True

    fake = _FakeRedis()
    rp = RedisReplayProtector("redis://localhost:6379/0", client=fake, fallback=ReplayProtector())
    rp.check_and_record("feishu:ch1:1:n1", now_ts=100.0, window_sec=300)
    assert fake.keys["im_replay:feishu:ch1:1:n1"] == ("1", 300)
    with pytest.raises(ChannelAuthError):
        rp.check_and_record("feishu:ch1:1:n1", now_ts=101.0, window_sec=300)

    class _DownRedis:
        def set(self, *args, **kwargs):
            raise ConnectionError("redis down")

    fallback = ReplayProtector()
    rp_down = RedisReplayProtector(
        "redis://localhost:6379/0", client=_DownRedis(), fallback=fallback
    )
    rp_down.check_and_record("dingtalk:ch2:1:sig", now_ts=100.0, window_sec=300)
    with pytest.raises(ChannelAuthError):
        rp_down.check_and_record("dingtalk:ch2:1:sig", now_ts=102.0, window_sec=300)


def test_metrics_middleware_uses_route_template() -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from backend.app.core.observability import HTTP_REQUESTS_TOTAL, MetricsMiddleware, metrics

    app = FastAPI()
    app.add_middleware(MetricsMiddleware)
    app.add_route("/metrics", metrics)

    @app.get("/items/{item_id}")
    async def read_item(item_id: str) -> dict[str, str]:
        return {"id": item_id}

    client = TestClient(app)
    resp = client.get("/items/abc-123-uuid")
    assert resp.status_code == 200
    assert (
        HTTP_REQUESTS_TOTAL.labels(method="GET", path="/items/{item_id}", status="200")._value.get()
        >= 1
    )


def test_mcp_query_graph_uses_graph_store_factory(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from backend.app.services.mcp import server as mcp_server

    called = {"flag": False}

    class _FakeGraphStore:
        def search_subgraph(self, **kwargs):
            called["flag"] = True
            return {"entities": [{"name": "ESP32-S3"}], "relations": []}

    monkeypatch.setattr(mcp_server, "get_graph_store", lambda _s, _cfg: _FakeGraphStore())
    monkeypatch.setattr(mcp_server, "_authorized_kb_ids", lambda _s, _t: ["kb-1"])

    class _FakeSession:
        def add(self, _obj) -> None:
            pass

        def commit(self) -> None:
            pass

    token = SimpleNamespace(created_by="u1", token_prefix="mcp_test")
    resp = mcp_server.handle_mcp_jsonrpc(
        _FakeSession(),  # type: ignore[arg-type]
        token=token,  # type: ignore[arg-type]
        payload={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "query_graph",
                "arguments": {"query": "ESP32-S3", "knowledge_base_id": "kb-1"},
            },
        },
        settings=make_test_settings(),
    )
    assert called["flag"] is True
    assert resp["result"]["structuredContent"]["entities"][0]["name"] == "ESP32-S3"


def test_get_replay_protector_selection() -> None:
    from backend.app.services.channels import get_replay_protector

    mem = get_replay_protector(None)
    assert isinstance(mem, ReplayProtector)
    mem_non_redis = get_replay_protector(make_test_settings(celery_broker_url="memory://"))
    assert mem_non_redis is mem
    r1 = get_replay_protector(make_test_settings(celery_broker_url="redis://127.0.0.1:6379/9"))
    r2 = get_replay_protector(make_test_settings(celery_broker_url="redis://127.0.0.1:6379/9"))
    assert isinstance(r1, RedisReplayProtector) and r1 is r2


def test_graph_store_factory_modes() -> None:
    from typing import Any, cast

    from sqlalchemy.orm import Session

    from backend.app.services.graph_rag import MySQLGraphStore, get_graph_backend_name
    from backend.app.services.graph_rag.factory import get_graph_store
    from backend.app.services.graph_rag.neo4j_store import Neo4jGraphStore

    fake_sess = cast(Session, object())
    mysql_cfg = make_test_settings(neo4j_enable=False)
    assert get_graph_backend_name(mysql_cfg) == "mysql"
    assert isinstance(get_graph_store(fake_sess, mysql_cfg), MySQLGraphStore)

    neo_cfg = make_test_settings(neo4j_enable=True, neo4j_uri="")
    assert get_graph_backend_name(neo_cfg) == "neo4j"
    assert isinstance(
        get_graph_store(fake_sess, neo_cfg, driver=cast(Any, object())),
        Neo4jGraphStore,
    )
    with pytest.raises(RuntimeError, match="NEO4J_URI"):
        get_graph_store(fake_sess, neo_cfg)


def test_setup_telemetry_graceful_without_otel() -> None:
    from fastapi import FastAPI

    from backend.app.core.telemetry import setup_telemetry

    app = FastAPI()
    assert setup_telemetry(app, make_test_settings(otel_enabled=False)) is False
    # 当前环境未安装可选的 opentelemetry 依赖包，应安全返回 False
    assert setup_telemetry(app, make_test_settings(otel_enabled=True)) is False


def test_kb_jobs_api_not_found_paths(client, user_factory, db_session) -> None:
    from backend.db.knowledge_models import KbRole, KnowledgeBase, KnowledgeBaseMember
    from backend.db.models import Role

    user, headers = user_factory("job_nf_user", role=Role.uploader)
    kb = KnowledgeBase(name="Jobs NF KB", created_by=user.id, tenant_id=user.tenant_id)
    db_session.add(kb)
    db_session.flush()
    db_session.add(
        KnowledgeBaseMember(knowledge_base_id=kb.id, user_id=user.id, role=KbRole.owner)
    )
    db_session.commit()

    assert (
        client.get(f"/api/knowledge-bases/{kb.id}/jobs/missing-job", headers=headers).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/knowledge-bases/{kb.id}/jobs/missing-job/cancel", headers=headers
        ).status_code
        == 404
    )
    assert client.get("/api/knowledge-bases/missing-kb/jobs", headers=headers).status_code == 404


def test_wiki_and_query_gate_domain_generalization() -> None:
    from types import SimpleNamespace

    from backend.app.services.qa.query_gate import generate_clarifications
    from backend.app.services.wiki.generator import (
        _is_noisy_wiki_entity_name,
        _select_source_summary_chunks,
    )

    assert _is_noisy_wiki_entity_name("合同编号模板", extra_noise_terms=["合同编号模板"]) is True
    assert _is_noisy_wiki_entity_name("esp_error_check") is False
    assert _is_noisy_wiki_entity_name("正点原子") is False

    chunks = [
        SimpleNamespace(content=f"内部广告页 www.vendor.example 第{i}行") for i in range(4)
    ] + [SimpleNamespace(content=f"核心合规条款与审批流程说明 第{i}条正文") for i in range(6)]
    picked = _select_source_summary_chunks(
        chunks,  # type: ignore[arg-type]
        limit=6,
        extra_boilerplate_patterns=[r"vendor\.example"],
    )
    assert all("vendor.example" not in c.content for c in picked)

    captured: list[str] = []

    class _CapLLM:
        def generate(self, messages):
            captured.append(messages[0]["content"])
            return '["审批流程", "违约条款"]'

        def stream(self, messages):
            yield self.generate(messages)

    opts = generate_clarifications(
        "报销标准",
        [{"content": "差旅报销审批规则与上限"}],
        settings=make_test_settings(qa_assistant_role="企业合规问答助手"),
        llm_provider=_CapLLM(),
    )
    assert opts == ["审批流程", "违约条款"]
    assert "你是企业合规问答助手" in captured[0]


def test_json_formatter_exc_info_and_unhandled_error_handler() -> None:
    import logging

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from backend.app.errors import register_exception_handlers
    from backend.app.logging_config import JsonFormatter

    fmt = JsonFormatter()
    try:
        raise RuntimeError("日志异常测试")
    except RuntimeError:
        import sys

        record = logging.LogRecord(
            name="test",
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg="出错",
            args=(),
            exc_info=sys.exc_info(),
        )
    rendered = json.loads(fmt.format(record))
    assert "RuntimeError: 日志异常测试" in rendered["exc_info"]

    app = FastAPI()
    register_exception_handlers(app)

    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("模拟未捕获异常")

    tc = TestClient(app, raise_server_exceptions=False)
    resp = tc.get("/boom")
    assert resp.status_code == 500
    assert resp.json() == {"code": 500, "message": "服务器内部错误", "data": None}


def test_health_dependencies_degraded_and_jobs_ensure_kb(
    client, user_factory, db_session, monkeypatch
) -> None:
    from fastapi import HTTPException

    from backend.app.api.jobs import _ensure_kb
    from backend.app.core import health as health_mod
    from backend.db.models import Role

    with pytest.raises(HTTPException) as exc_info:
        _ensure_kb(db_session, "missing-kb-id")
    assert exc_info.value.status_code == 404

    _, headers = user_factory("health_dep_user", role=Role.admin)

    def _boom_engine():
        raise RuntimeError("db down")

    monkeypatch.setattr(health_mod, "get_engine", _boom_engine)
    monkeypatch.setattr(
        "backend.app.config.get_settings",
        lambda: make_test_settings(
            celery_broker_url="redis://127.0.0.1:1/0",
            isolated_milvus_uri="",
            milvus_uri="",
        ),
    )

    resp = client.get("/health/dependencies", headers=headers)
    assert resp.status_code == 503
    body = resp.json()
    assert body["status"] == "unavailable"
    assert body["checks"]["database"] == "down"
    assert body["checks"]["broker"] == "down"
    assert body["checks"]["vector_store"] == "unconfigured"
    assert body["checks"]["worker"] == "down"




