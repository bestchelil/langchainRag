"""Extension-3A Connectors REST API 端到端集成测试（RBAC、脱敏、异步、检索联动与级联删除）。"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.services.connectors import tasks as connector_tasks
from backend.db.connector_models import ConnectorSyncJob, DataSourceConnector
from backend.db.knowledge_models import KbRole, KnowledgeBase, KnowledgeBaseMember, KnowledgeSource
from tests.conftest import make_test_settings


def _seed_kb_with_roles(db_session: Session, user_factory, tenant_factory):
    tenant_a = tenant_factory("conn-tenant-a")
    tenant_b = tenant_factory("conn-tenant-b")
    owner, owner_headers = user_factory("conn_owner", tenant_id=tenant_a.id)
    editor, editor_headers = user_factory("conn_editor", tenant_id=tenant_a.id)
    viewer, viewer_headers = user_factory("conn_viewer", tenant_id=tenant_a.id)
    outsider, outsider_headers = user_factory("conn_outsider", tenant_id=tenant_b.id)

    kb = KnowledgeBase(name="Connectors E2E KB", created_by=owner.id, tenant_id=tenant_a.id)
    db_session.add(kb)
    db_session.flush()
    db_session.add_all(
        [
            KnowledgeBaseMember(knowledge_base_id=kb.id, user_id=owner.id, role=KbRole.owner),
            KnowledgeBaseMember(knowledge_base_id=kb.id, user_id=editor.id, role=KbRole.editor),
            KnowledgeBaseMember(knowledge_base_id=kb.id, user_id=viewer.id, role=KbRole.viewer),
        ]
    )
    db_session.commit()
    return kb, owner_headers, editor_headers, viewer_headers, outsider_headers


def test_connectors_api_rbac_secret_masking_and_e2e_sync(
    client: TestClient,
    db_session: Session,
    user_factory,
    tenant_factory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    (allowed / "arch.md").write_text(
        "# 平台架构\n\nConnectors 模块统一经由 Phase 2 入库管道进行解析和切片。",
        encoding="utf-8",
    )

    test_settings = make_test_settings(
        kb_asset_dir=tmp_path / "kb_assets",
        connector_secret_key="api-e2e-connector-secret",
        connector_local_allowed_roots=[str(allowed)],
    )
    from backend.app.api import connectors as connectors_api
    from backend.app.config import get_settings

    client.app.dependency_overrides[get_settings] = lambda: test_settings  # type: ignore[attr-defined]
    client.app.dependency_overrides[connectors_api.get_settings] = lambda: test_settings  # type: ignore[attr-defined]
    monkeypatch.setattr(connector_tasks, "get_settings", lambda: test_settings)

    kb, owner_h, editor_h, viewer_h, outsider_h = _seed_kb_with_roles(
        db_session, user_factory, tenant_factory
    )
    base = f"/api/knowledge-bases/{kb.id}/connectors"

    # 1. 未知类型返回 422，越界路径返回 422
    r_unknown = client.post(
        base,
        headers=editor_h,
        json={"connector_type": "unknown_src", "name": "Unknown", "config": {}},
    )
    assert r_unknown.status_code == 422

    r_bad_path = client.post(
        base,
        headers=editor_h,
        json={"connector_type": "local_dir", "name": "Bad", "config": {"path": "../etc"}},
    )
    assert r_bad_path.status_code == 422

    # 2. 创建 web_crawl 连接器验证 Secret 加密与脱敏（viewer 禁止创建）
    r_viewer_post = client.post(
        base,
        headers=viewer_h,
        json={
            "connector_type": "web_crawl",
            "name": "Web Docs",
            "config": {"urls": ["https://8.8.8.8/docs"]},
            "secrets": {"bearer_token": "super-secret-token-9876"},
        },
    )
    assert r_viewer_post.status_code == 403

    monkeypatch.setattr(
        "backend.app.services.connectors.security.socket.getaddrinfo",
        lambda host, port, type=0: [(2, 1, 6, "", ("93.184.216.34", 443))],
    )
    r_web = client.post(
        base,
        headers=editor_h,
        json={
            "connector_type": "web_crawl",
            "name": "Web Docs",
            "config": {"urls": ["https://example.com/docs"]},
            "secrets": {"bearer_token": "super-secret-token-9876"},
        },
    )
    assert r_web.status_code == 201
    web_data = r_web.json()
    assert web_data["secret_keys"] == ["bearer_token"]
    assert web_data["secrets_masked"]["bearer_token"] == "****9876"
    assert "super-secret-token-9876" not in r_web.text

    # 跨租户拒绝访问
    assert client.get(base, headers=outsider_h).status_code == 403
    # viewer 可读列表且不含明文秘钥
    r_list = client.get(base, headers=viewer_h)
    assert r_list.status_code == 200
    assert "super-secret-token-9876" not in r_list.text

    # PATCH 传入掩码值保留原秘钥，传 clear_secrets 清除
    r_patch_keep = client.patch(
        f"{base}/{web_data['id']}",
        headers=editor_h,
        json={"secrets": {"bearer_token": "****9876"}},
    )
    assert r_patch_keep.status_code == 200
    assert r_patch_keep.json()["secrets_masked"]["bearer_token"] == "****9876"

    r_patch_clear = client.patch(
        f"{base}/{web_data['id']}",
        headers=editor_h,
        json={"clear_secrets": ["bearer_token"]},
    )
    assert r_patch_clear.status_code == 200
    assert r_patch_clear.json()["secret_keys"] == []

    # 3. 创建 local_dir 连接器并同步触发
    r_local = client.post(
        base,
        headers=editor_h,
        json={
            "connector_type": "local_dir",
            "name": "Local Docs",
            "config": {"path": str(allowed)},
        },
    )
    assert r_local.status_code == 201
    local_id = r_local.json()["id"]

    # viewer 不能触发同步
    assert client.post(f"{base}/{local_id}/sync", headers=viewer_h).status_code == 403

    r_sync = client.post(f"{base}/{local_id}/sync", headers=editor_h)
    assert r_sync.status_code == 200
    job = r_sync.json()
    assert job["status"] == "success"
    assert job["added_count"] == 1

    # 验证同步任务历史与详情接口
    r_jobs = client.get(f"{base}/{local_id}/jobs", headers=viewer_h)
    assert r_jobs.status_code == 200
    assert len(r_jobs.json()) == 1
    assert client.get(f"{base}/{local_id}/jobs/{job['id']}", headers=viewer_h).status_code == 200

    # 验证异步触发模式（Mock Celery .delay）
    (allowed / "extra.txt").write_text("增量新增文本内容。", encoding="utf-8")
    monkeypatch.setattr(
        connector_tasks,
        "get_session_factory",
        lambda: lambda: Session(bind=db_session.get_bind()),
    )
    monkeypatch.setattr(
        "backend.app.api.connectors.sync_connector_task.delay",
        lambda kb_id, cid, jid: connector_tasks.sync_connector_task(kb_id, cid, jid),
    )
    r_async = client.post(f"{base}/{local_id}/sync?async_process=true", headers=editor_h)
    assert r_async.status_code == 200
    r_async_job = client.get(f"{base}/{local_id}/jobs/{r_async.json()['id']}", headers=viewer_h)
    assert r_async_job.json()["status"] == "success"
    assert r_async_job.json()["added_count"] == 1

    # 4. 验证同步来源已通过 Phase 2 管道就绪且可通过列表接口查询
    r_sources = client.get(
        f"/api/knowledge-bases/{kb.id}/sources",
        headers=viewer_h,
        params={"include_meta": True},
    )
    assert r_sources.status_code == 200
    sources = r_sources.json()
    assert len(sources) == 2
    assert all(s["status"] == "ready" for s in sources)
    assert {s["filename"] for s in sources} == {"arch.md", "extra.txt"}

    # 5. 删除连接器（delete_sources=false 保留来源，或删除 KB 彻底级联清理）
    r_del_web = client.delete(f"{base}/{web_data['id']}", headers=editor_h)
    assert r_del_web.status_code == 204

    r_del_kb = client.delete(f"/api/knowledge-bases/{kb.id}", headers=owner_h)
    assert r_del_kb.status_code == 204

    assert db_session.scalar(
        select(DataSourceConnector.id).where(DataSourceConnector.knowledge_base_id == kb.id)
    ) is None
    assert db_session.scalar(
        select(ConnectorSyncJob.id).where(ConnectorSyncJob.knowledge_base_id == kb.id)
    ) is None
    assert db_session.scalar(
        select(KnowledgeSource.id).where(KnowledgeSource.knowledge_base_id == kb.id)
    ) is None
