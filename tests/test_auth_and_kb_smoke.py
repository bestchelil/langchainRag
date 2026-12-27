"""鉴权、多知识库 RBAC 隔离与最小问答会话冒烟测试。"""

from fastapi.testclient import TestClient

from backend.db.models import Role


def test_auth_login_and_me(client: TestClient, user_factory) -> None:
    user, headers = user_factory("alice", password="pw-alice", role=Role.uploader)

    token_resp = client.post(
        "/api/auth/token",
        data={"username": "alice", "password": "pw-alice"},
    )
    assert token_resp.status_code == 200
    assert token_resp.json()["data"]["access_token"]

    me_resp = client.get("/api/auth/me", headers=headers)
    assert me_resp.status_code == 200
    assert me_resp.json()["data"]["user"]["id"] == user.id

    # 默认关闭限流：连续尝试超过 5 次不会触发 429
    for _ in range(7):
        resp = client.post(
            "/api/auth/token",
            data={"username": "alice", "password": "wrong-password"},
        )
        assert resp.status_code == 401


def test_kb_crud_and_tenant_rbac_isolation(
    client: TestClient, user_factory, tenant_factory
) -> None:
    t1 = tenant_factory("tenant-a")
    t2 = tenant_factory("tenant-b")
    _, owner_headers = user_factory("owner_a", role=Role.uploader, tenant_id=t1.id)
    _, outsider_headers = user_factory("other_b", role=Role.uploader, tenant_id=t2.id)

    create_resp = client.post(
        "/api/knowledge-bases",
        json={"name": "研发知识库", "description": "核心测试库"},
        headers=owner_headers,
    )
    assert create_resp.status_code == 201
    kb_id = create_resp.json()["id"]

    # 同库 owner 可查详情
    detail = client.get(f"/api/knowledge-bases/{kb_id}", headers=owner_headers)
    assert detail.status_code == 200
    assert detail.json()["name"] == "研发知识库"

    # 跨租户访问被拒绝
    denied = client.get(f"/api/knowledge-bases/{kb_id}", headers=outsider_headers)
    assert denied.status_code == 403

    # 删除知识库
    deleted = client.delete(f"/api/knowledge-bases/{kb_id}", headers=owner_headers)
    assert deleted.status_code == 204


def test_chat_session_lifecycle_and_rag_sse(
    client: TestClient, user_factory, monkeypatch
) -> None:
    _, headers = user_factory("chatter", role=Role.uploader)
    kb_resp = client.post(
        "/api/knowledge-bases",
        json={"name": "对话测试库"},
        headers=headers,
    )
    assert kb_resp.status_code == 201
    kb_id = kb_resp.json()["id"]

    sess_resp = client.post(
        "/api/chat/sessions",
        json={"title": "测试会话", "knowledge_base_ids": [kb_id], "agent_mode": "rag"},
        headers=headers,
    )
    assert sess_resp.status_code == 201
    sess_id = sess_resp.json()["id"]

    from backend.app.api.chat import get_chat_model_fn

    client.app.dependency_overrides[get_chat_model_fn] = lambda: (lambda _msgs: "模拟问答结果")  # type: ignore[attr-defined]
    sse_resp = client.post(
        f"/api/chat/sessions/{sess_id}/messages",
        json={"content": "你好"},
        headers=headers,
    )
    assert sse_resp.status_code == 200
    assert "模拟问答结果" in sse_resp.text
