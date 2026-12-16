"""Extension-3C 测试：MCP Server 只读协议与 IM Channels（飞书/钉钉/企微）验签防重放。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.services.channels import ChannelAuthError, ReplayProtector, handle_channel_webhook
from backend.app.services.mcp import handle_mcp_jsonrpc
from backend.app.services.retrieval.models import CitationItem, ContextBlock, EvidenceBundle
from backend.db.chat_models import ChatMessage, ChatSession
from backend.db.graph_models import KgEntity, KgRelation
from backend.db.integration_models import ImChannel, ImChannelSessionMap, McpApiToken
from backend.db.knowledge_models import KbRole, KnowledgeBase, KnowledgeBaseMember
from backend.db.models import AuditLog, Role
from tests.conftest import make_test_settings


def _seed_kb(db_session: Session, user_factory, tenant_factory):
    tenant_a = tenant_factory("ext3c-tenant-a")
    tenant_b = tenant_factory("ext3c-tenant-b")
    owner, owner_h = user_factory("ext3c_owner", tenant_id=tenant_a.id, role=Role.uploader)
    viewer, viewer_h = user_factory("ext3c_viewer", tenant_id=tenant_a.id, role=Role.viewer)
    outsider, outsider_h = user_factory("ext3c_outsider", tenant_id=tenant_b.id, role=Role.uploader)

    kb1 = KnowledgeBase(name="Ext3C KB1", created_by=owner.id, tenant_id=tenant_a.id)
    kb2 = KnowledgeBase(name="Ext3C KB2", created_by=owner.id, tenant_id=tenant_a.id)
    db_session.add_all([kb1, kb2])
    db_session.flush()
    db_session.add_all(
        [
            KnowledgeBaseMember(knowledge_base_id=kb1.id, user_id=owner.id, role=KbRole.owner),
            KnowledgeBaseMember(knowledge_base_id=kb1.id, user_id=viewer.id, role=KbRole.viewer),
            KnowledgeBaseMember(knowledge_base_id=kb2.id, user_id=owner.id, role=KbRole.owner),
        ]
    )
    e1 = KgEntity(knowledge_base_id=kb1.id, name="Milvus", entity_type="Database")
    e2 = KgEntity(knowledge_base_id=kb1.id, name="BM25", entity_type="Algorithm")
    db_session.add_all([e1, e2])
    db_session.flush()
    db_session.add(
        KgRelation(
            knowledge_base_id=kb1.id,
            source_entity_id=e1.id,
            target_entity_id=e2.id,
            relation_type="SUPPORTS",
        )
    )
    db_session.commit()
    return kb1, kb2, owner_h, viewer_h, outsider_h


def test_mcp_server_tokens_rbac_and_jsonrpc_tools(
    client: TestClient,
    db_session: Session,
    user_factory,
    tenant_factory,
    tmp_path: Path,
) -> None:
    kb1, kb2, owner_h, viewer_h, outsider_h = _seed_kb(db_session, user_factory, tenant_factory)

    # 默认 mcp_enabled=False -> 503
    assert (
        client.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code
        == 503
    )

    settings_on = make_test_settings(kb_asset_dir=tmp_path / "kb_assets", mcp_enabled=True)
    from backend.app.api import mcp_server as mcp_api

    client.app.dependency_overrides[mcp_api.get_settings] = lambda: settings_on  # type: ignore[attr-defined]

    # 跨租户与 viewer 不可为 kb1 签发 Token
    assert (
        client.post(
            "/api/mcp/tokens",
            headers=outsider_h,
            json={"name": "Bad", "knowledge_base_ids": [kb1.id]},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/mcp/tokens",
            headers=viewer_h,
            json={"name": "Bad", "knowledge_base_ids": [kb1.id]},
        ).status_code
        == 403
    )

    # owner 仅绑定 kb1 创建 Token
    r_tok = client.post(
        "/api/mcp/tokens",
        headers=owner_h,
        json={"name": "Cursor ReadOnly", "knowledge_base_ids": [kb1.id]},
    )
    assert r_tok.status_code == 201
    raw_token = r_tok.json()["token"]
    tok_id = r_tok.json()["id"]
    assert raw_token.startswith("mcp_")

    # 列表不泄露明文或 hash
    r_list = client.get("/api/mcp/tokens", headers=owner_h)
    assert r_list.status_code == 200
    assert raw_token not in r_list.text

    # 无效 Token 401
    assert (
        client.post(
            "/api/mcp",
            headers={"Authorization": "Bearer mcp_invalid"},
            json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
        ).status_code
        == 401
    )

    mcp_headers = {"Authorization": f"Bearer {raw_token}"}
    r_init = client.post(
        "/api/mcp",
        headers=mcp_headers,
        json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
    )
    assert r_init.status_code == 200
    assert r_init.json()["result"]["serverInfo"]["name"] == "langchainrag-mcp"

    r_tools = client.post(
        "/api/mcp",
        headers=mcp_headers,
        json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    )
    assert {t["name"] for t in r_tools.json()["result"]["tools"]} == {
        "search_knowledge",
        "query_graph",
    }

    # query_graph 命中 kb1 图谱，越权查 kb2 被 403 拦截
    r_graph = client.post(
        "/api/mcp",
        headers=mcp_headers,
        json={
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "query_graph",
                "arguments": {"query": "Milvus", "knowledge_base_id": kb1.id},
            },
        },
    )
    assert r_graph.status_code == 200
    assert len(r_graph.json()["result"]["structuredContent"]["entities"]) >= 1

    r_unauth_kb = client.post(
        "/api/mcp",
        headers=mcp_headers,
        json={
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "query_graph",
                "arguments": {"query": "Milvus", "knowledge_base_id": kb2.id},
            },
        },
    )
    assert r_unauth_kb.status_code == 403

    # search_knowledge 复用 retriever 并写入 AuditLog
    tok_row = db_session.get(McpApiToken, tok_id)
    assert tok_row is not None

    class _FakeRetriever:
        def retrieve(self, *, query: str, knowledge_base_ids, options=None):
            del query, options
            return EvidenceBundle(
                query="Milvus",
                knowledge_base_ids=list(knowledge_base_ids),
                budget_chars=2000,
                context_blocks=[
                    ContextBlock(
                        block_id="c1",
                        parent_id=None,
                        source_id="s1",
                        knowledge_base_id=kb1.id,
                        filename="guide.md",
                        sequence=1,
                        content="Milvus 2.5 支持 BM25 稀疏向量。",
                    )
                ],
                citations=[
                    CitationItem(
                        index=1,
                        chunk_id="c1",
                        source_id="s1",
                        knowledge_base_id=kb1.id,
                        filename="guide.md",
                        page=1,
                        sequence=1,
                        content="Milvus 2.5 支持 BM25 稀疏向量。",
                        score=0.95,
                    )
                ],
            )

    res_search = handle_mcp_jsonrpc(
        db_session,
        token=tok_row,
        payload={
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": "search_knowledge", "arguments": {"query": "Milvus"}},
        },
        settings=settings_on,
        retriever=_FakeRetriever(),  # type: ignore[arg-type]
    )
    assert "Milvus 2.5" in res_search["result"]["content"][0]["text"]
    assert (
        db_session.scalar(
            select(AuditLog.id).where(AuditLog.action == "mcp:search_knowledge").limit(1)
        )
        is not None
    )

    # 过期 Token 拒绝
    tok_row.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    db_session.commit()
    assert (
        client.post(
            "/api/mcp",
            headers=mcp_headers,
            json={"jsonrpc": "2.0", "id": 6, "method": "ping"},
        ).status_code
        == 401
    )

    # 删除 Token
    assert client.delete(f"/api/mcp/tokens/{tok_id}", headers=owner_h).status_code == 204


def test_im_channels_signature_replay_and_rag_dispatch(
    client: TestClient,
    db_session: Session,
    user_factory,
    tenant_factory,
    tmp_path: Path,
) -> None:
    kb1, _kb2, owner_h, viewer_h, _outsider_h = _seed_kb(db_session, user_factory, tenant_factory)

    # 默认 channels_enabled=False -> 503
    assert client.post("/api/channels/webhook/nonexistent", json={}).status_code == 503

    settings_on = make_test_settings(
        kb_asset_dir=tmp_path / "kb_assets",
        channels_enabled=True,
        connector_secret_key="ext3c-channel-secret",
    )
    from backend.app.api import channels as channels_api

    client.app.dependency_overrides[channels_api.get_settings] = lambda: settings_on  # type: ignore[attr-defined]

    ch_base = f"/api/knowledge-bases/{kb1.id}/channels"
    # viewer 不可创建渠道
    assert (
        client.post(
            ch_base,
            headers=viewer_h,
            json={
                "platform": "feishu",
                "name": "Feishu Bot",
                "secrets": {"encrypt_key": "fk-123456"},
            },
        ).status_code
        == 403
    )

    r_ch = client.post(
        ch_base,
        headers=owner_h,
        json={"platform": "feishu", "name": "Feishu Bot", "secrets": {"encrypt_key": "fk-123456"}},
    )
    assert r_ch.status_code == 201
    assert r_ch.json()["secrets_masked"]["encrypt_key"] == "****3456"
    assert "fk-123456" not in r_ch.text
    ch_id = r_ch.json()["id"]

    # 1. 飞书 URL Verification 握手（真实走 HTTP Webhook 端点）
    now_ts = time.time()
    ts_str = str(int(now_ts))
    nonce = "n-1001"
    challenge_body = json.dumps({"type": "url_verification", "challenge": "ch-ok"}).encode("utf-8")
    sig = hashlib.sha256(f"{ts_str}{nonce}fk-123456".encode() + challenge_body).hexdigest()
    r_hook = client.post(
        f"/api/channels/webhook/{ch_id}",
        content=challenge_body,
        headers={
            "X-Lark-Request-Timestamp": ts_str,
            "X-Lark-Request-Nonce": nonce,
            "X-Lark-Signature": sig,
        },
    )
    assert r_hook.status_code == 200
    assert r_hook.json() == {"challenge": "ch-ok"}

    # 同 Nonce 重放 -> 401
    r_replay = client.post(
        f"/api/channels/webhook/{ch_id}",
        content=challenge_body,
        headers={
            "X-Lark-Request-Timestamp": ts_str,
            "X-Lark-Request-Nonce": nonce,
            "X-Lark-Signature": sig,
        },
    )
    assert r_replay.status_code == 401

    # 2. 钉钉与企业微信签名 + RAG 问答闭环 + AuditLog
    ch_row = db_session.get(ImChannel, ch_id)
    assert ch_row is not None
    ask_body = json.dumps(
        {
            "event": {
                "message": {
                    "chat_id": "oc_123",
                    "content": json.dumps({"text": "什么是 Milvus？"}),
                }
            }
        }
    ).encode("utf-8")
    nonce2 = "n-1002"
    sig2 = hashlib.sha256(f"{ts_str}{nonce2}fk-123456".encode() + ask_body).hexdigest()

    class _FakeQAService:
        def stream_answer(self, *, query: str, knowledge_base_ids, options=None, gate_enabled=None):
            del query, options, gate_enabled
            yield {
                "event": "done",
                "data": {
                    "answer": f"基于知识库 {knowledge_base_ids[0]}：Milvus 是向量数据库。",
                    "citations": [{"chunk_id": "c1", "filename": "guide.md"}],
                    "status": "generated",
                },
            }

    protector = ReplayProtector()
    res_ask = handle_channel_webhook(
        db_session,
        channel=ch_row,
        headers={
            "X-Lark-Request-Timestamp": ts_str,
            "X-Lark-Request-Nonce": nonce2,
            "X-Lark-Signature": sig2,
        },
        raw_body=ask_body,
        settings=settings_on,
        qa_service=_FakeQAService(),  # type: ignore[arg-type]
        now_ts=now_ts,
        replay_protector=protector,
    )
    assert "Milvus 是向量数据库" in res_ask["reply"]
    sess = db_session.get(ChatSession, res_ask["session_id"])
    assert sess is not None and sess.agent_mode == "rag"
    assert (
        db_session.scalar(
            select(ChatMessage.id).where(ChatMessage.session_id == sess.id).limit(1)
        )
        is not None
    )
    assert (
        db_session.scalar(
            select(AuditLog.id).where(AuditLog.action == "channel:feishu:ask").limit(1)
        )
        is not None
    )

    # 钉钉签名验证
    r_dt = client.post(
        ch_base,
        headers=owner_h,
        json={"platform": "dingtalk", "name": "DT Bot", "secrets": {"app_secret": "dt-sec-999"}},
    )
    dt_row = db_session.get(ImChannel, r_dt.json()["id"])
    assert dt_row is not None
    dt_ts = str(int(now_ts * 1000))
    dt_sign = base64.b64encode(
        hmac.new(b"dt-sec-999", f"{dt_ts}\ndt-sec-999".encode(), hashlib.sha256).digest()
    ).decode("ascii")
    dt_body = json.dumps({"conversationId": "dt_1", "text": {"content": "你好"}}).encode("utf-8")
    res_dt = handle_channel_webhook(
        db_session,
        channel=dt_row,
        headers={"timestamp": dt_ts, "sign": dt_sign},
        raw_body=dt_body,
        settings=settings_on,
        qa_service=_FakeQAService(),  # type: ignore[arg-type]
        now_ts=now_ts,
        replay_protector=protector,
    )
    assert "Milvus 是向量数据库" in res_dt["reply"]

    # 过期时间戳拒绝
    with pytest.raises(ChannelAuthError):
        handle_channel_webhook(
            db_session,
            channel=dt_row,
            headers={"timestamp": str(int((now_ts - 900) * 1000)), "sign": dt_sign},
            raw_body=dt_body,
            settings=settings_on,
            qa_service=_FakeQAService(),  # type: ignore[arg-type]
            now_ts=now_ts,
            replay_protector=protector,
        )

    # 删除知识库级联清理渠道与会话映射
    assert client.delete(f"/api/knowledge-bases/{kb1.id}", headers=owner_h).status_code == 204
    assert (
        db_session.scalar(
            select(ImChannel.id).where(ImChannel.knowledge_base_id == kb1.id)
        )
        is None
    )
    assert (
        db_session.scalar(
            select(ImChannelSessionMap.id).where(ImChannelSessionMap.channel_id == ch_id)
        )
        is None
    )
