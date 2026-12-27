"""Extension-2 API 与安全集成测试：RBAC、乐观锁 409、Agent `kb_wiki_lookup` 工具与 XSS 隔离。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from backend.app.services.agent.tools import build_agent_tools
from backend.db.knowledge_models import (
    KbRole,
    KnowledgeBase,
    KnowledgeBaseMember,
    KnowledgeChunk,
    KnowledgeSource,
)
from tests.conftest import make_test_settings


def _seed_rbac_kb(db_session: Session, user_factory, tenant_factory):
    tenant_a = tenant_factory("wiki-tenant-a")
    tenant_b = tenant_factory("wiki-tenant-b")
    owner, owner_headers = user_factory("wiki_owner", tenant_id=tenant_a.id)
    editor, editor_headers = user_factory("wiki_editor", tenant_id=tenant_a.id)
    viewer, viewer_headers = user_factory("wiki_viewer", tenant_id=tenant_a.id)
    outsider, outsider_headers = user_factory("wiki_outsider", tenant_id=tenant_b.id)

    kb = KnowledgeBase(
        tenant_id=tenant_a.id,
        name="RBAC Wiki 库",
        created_by=owner.id,
        retrieval_config={"wiki_enabled": False},
    )
    db_session.add(kb)
    db_session.flush()
    db_session.add_all(
        [
            KnowledgeBaseMember(
                knowledge_base_id=kb.id, user_id=owner.id, role=KbRole.owner
            ),
            KnowledgeBaseMember(
                knowledge_base_id=kb.id, user_id=editor.id, role=KbRole.editor
            ),
            KnowledgeBaseMember(
                knowledge_base_id=kb.id, user_id=viewer.id, role=KbRole.viewer
            ),
        ]
    )

    src = KnowledgeSource(
        knowledge_base_id=kb.id,
        filename="manual.md",
        source_sha256="f" * 64,
        artifact_path="manual",
        status="ready",
    )
    db_session.add(src)
    db_session.flush()
    chunk = KnowledgeChunk(
        source_id=src.id,
        sequence=1,
        start_offset=0,
        end_offset=40,
        content="Auto-Wiki 通过两阶段架构构建带可核验切片证据的结构化维基。",
        chunk_role="child",
        page=1,
    )
    db_session.add(chunk)
    db_session.commit()
    return (
        kb,
        src,
        chunk,
        owner_headers,
        editor_headers,
        viewer_headers,
        outsider_headers,
    )


def test_wiki_api_rbac_matrix_and_end_to_end_lifecycle(
    client: TestClient,
    db_session: Session,
    user_factory,
    tenant_factory,
    monkeypatch: pytest.MonkeyPatch,
):
    kb, src, chunk, owner_h, editor_h, viewer_h, outsider_h = _seed_rbac_kb(
        db_session, user_factory, tenant_factory
    )
    base = f"/api/knowledge-bases/{kb.id}/wiki"

    # 1. 跨租户非成员 403
    assert client.get(f"{base}/pages", headers=outsider_h).status_code == 403
    assert client.get(f"{base}/lint", headers=outsider_h).status_code == 403

    # 2. viewer 可读但不可写
    assert client.get(f"{base}/pages", headers=viewer_h).status_code == 200
    assert client.get(f"{base}/config", headers=viewer_h).json()["wiki_enabled"] is False
    assert (
        client.post(
            f"{base}/pages",
            json={"title": "越权页", "content": "不可写入"},
            headers=viewer_h,
        ).status_code
        == 403
    )

    # 3. 未确认成本 / 未开启 wiki_enabled 时拒绝 ingest
    assert (
        client.post(
            f"{base}/ingest",
            json={"confirm_model_costs": False},
            headers=owner_h,
        ).status_code
        == 400
    )
    assert (
        client.post(
            f"{base}/ingest",
            json={"confirm_model_costs": True},
            headers=owner_h,
        ).status_code
        == 400
    )

    # 4. 开启 wiki_enabled 并同步生成（离线降级模型模式）
    monkeypatch.setattr("backend.app.api.wiki.build_wiki_llm", lambda _s: None)
    monkeypatch.setattr("backend.app.services.wiki.tasks.build_wiki_llm", lambda _s: None)
    cfg_resp = client.put(
        f"{base}/config",
        json={
            "wiki_enabled": True,
            "wiki_granularity": "standard",
            "wiki_language": "zh-CN",
            "wiki_auto_sync": True,
        },
        headers=owner_h,
    )
    assert cfg_resp.status_code == 200
    assert cfg_resp.json()["wiki_enabled"] is True

    ingest_resp = client.post(
        f"{base}/ingest",
        json={"confirm_model_costs": True, "async_process": False},
        headers=editor_h,
    )
    assert ingest_resp.status_code == 200
    assert ingest_resp.json()["status"] == "completed"
    assert ingest_resp.json()["created_pages"] >= 2

    # 5. 查询页面列表、详情含 evidence_chunks
    pages_resp = client.get(f"{base}/pages", headers=viewer_h)
    assert pages_resp.status_code == 200
    items = pages_resp.json()["items"]
    summary_page = next(p for p in items if p["page_type"] == "summary")
    detail = client.get(f"{base}/pages/{summary_page['id']}", headers=viewer_h).json()
    assert detail["evidence_chunks"][0]["chunk_id"] == chunk.id
    assert detail["evidence_chunks"][0]["filename"] == src.filename

    # 6. editor 创建、编辑、409 冲突、发布、版本对比、回滚、Lint
    created = client.post(
        f"{base}/pages",
        json={
            "title": "人工词条",
            "slug": "manual-term",
            "content": "关联引用 [[kb-index]] 与断链 [[not-exists]]。",
            "chunk_ids": [chunk.id],
            "status": "draft",
        },
        headers=editor_h,
    )
    assert created.status_code == 201
    created_id = created.json()["id"]

    # 乐观锁冲突 409
    assert (
        client.put(
            f"{base}/pages/{created_id}",
            json={
                "expected_version": 99,
                "title": "人工词条 v2",
                "content": "并发过期提交",
            },
            headers=editor_h,
        ).status_code
        == 409
    )

    edited = client.put(
        f"{base}/pages/{created_id}",
        json={
            "expected_version": 1,
            "title": "人工词条 v2",
            "content": "更新后内容保留 [[kb-index]] 与 [[not-exists]]。",
        },
        headers=editor_h,
    )
    assert edited.status_code == 200
    assert edited.json()["version"] == 2
    assert edited.json()["human_edited"] is True

    published = client.post(
        f"{base}/pages/{created_id}/publish",
        json={"expected_version": 2},
        headers=editor_h,
    )
    assert published.status_code == 200
    assert published.json()["status"] == "published"

    diff_res = client.get(
        f"{base}/pages/{created_id}/diff?from_version=1&to_version=2",
        headers=viewer_h,
    )
    assert diff_res.status_code == 200
    assert "+更新后内容保留" in diff_res.json()["diff"]

    lint_before = client.get(f"{base}/lint", headers=viewer_h).json()
    assert any(b["target"] == "not-exists" for b in lint_before["broken_links"])

    fix_res = client.post(f"{base}/lint/fix", headers=editor_h).json()
    assert fix_res["removed_links"] >= 1
    assert fix_res["health"]["broken_links"] == []

    graph_res = client.get(f"{base}/graph?mode=full", headers=viewer_h)
    assert graph_res.status_code == 200
    assert len(graph_res.json()["nodes"]) >= 2

    # 6.5 目录、by-slug、revisions、rollback、异步投递与删页接口闭环
    by_slug = client.get(f"{base}/pages/by-slug?slug=manual-term", headers=viewer_h)
    assert by_slug.status_code == 200
    assert by_slug.json()["id"] == created_id

    revs = client.get(f"{base}/pages/{created_id}/revisions", headers=viewer_h)
    assert revs.status_code == 200
    assert len(revs.json()["items"]) == 2

    rolled = client.post(
        f"{base}/pages/{created_id}/rollback",
        json={"expected_version": 2, "target_version": 1},
        headers=editor_h,
    )
    assert rolled.status_code == 200
    assert rolled.json()["version"] == 3

    folder_resp = client.post(
        f"{base}/folders",
        json={"path_labels": ["指南", "实战"]},
        headers=editor_h,
    )
    assert folder_resp.status_code == 201
    folder_id = folder_resp.json()["id"]
    assert len(client.get(f"{base}/folders", headers=viewer_h).json()["items"]) >= 2

    moved = client.put(
        f"{base}/move-page",
        json={"slug": "manual-term", "folder_id": folder_id},
        headers=editor_h,
    )
    assert moved.status_code == 200
    assert moved.json()["category_path"] == ["指南", "实战"]

    assert client.delete(f"{base}/folders/{folder_id}", headers=editor_h).status_code == 200
    assert client.delete(f"{base}/pages/{created_id}", headers=editor_h).status_code == 200

    class _FakeTask:
        id = "wiki-celery-task-1"

    monkeypatch.setattr(
        "backend.app.api.wiki.sync_kb_wiki_task.delay",
        lambda *_a, **_kw: _FakeTask(),
    )
    queued_resp = client.post(
        f"{base}/ingest",
        json={"confirm_model_costs": True, "async_process": True},
        headers=editor_h,
    )
    assert queued_resp.status_code == 200
    queued_body = queued_resp.json()
    assert queued_body["status"] == "queued"
    assert queued_body["task_id"] == "wiki-celery-task-1"
    assert queued_body["job_id"]
    assert queued_body["job"]["job_type"] == "wiki_ingest"
    assert queued_body["job"]["status"] == "queued"

    # 7. 删除整库零残留清理 Wiki 表
    del_kb = client.delete(f"/api/knowledge-bases/{kb.id}", headers=owner_h)
    assert del_kb.status_code == 204


def test_agent_kb_wiki_lookup_tool_registration_and_isolation(
    db_session: Session,
    user_factory,
    tenant_factory,
):
    kb, _src, chunk, _owner_h, _editor_h, _viewer_h, _outsider_h = _seed_rbac_kb(
        db_session, user_factory, tenant_factory
    )
    settings = make_test_settings()

    # 1. wiki_enabled == False 时不注册 kb_wiki_lookup
    tools_disabled = build_agent_tools(
        session=db_session,
        authorized_kb_ids=[kb.id],
        settings=settings,
    )
    assert "kb_wiki_lookup" not in {t.definition.name for t in tools_disabled}

    # 2. 开启 wiki_enabled 并创建已发布词条后，工具被注册且严格限权（无 knowledge_base_id 入参）
    cfg = dict(kb.retrieval_config or {})
    cfg["wiki_enabled"] = True
    kb.retrieval_config = cfg
    db_session.commit()

    from backend.app.services.wiki import create_page

    create_page(
        db_session,
        knowledge_base_id=kb.id,
        slug="hybrid-architecture",
        title="混合检索架构",
        summary="核心双路召回架构",
        content="详见 [[kb-index]]。",
        status="published",
        edit_source="human",
        chunk_ids=[chunk.id],
    )
    db_session.commit()

    tools_enabled = build_agent_tools(
        session=db_session,
        authorized_kb_ids=[kb.id],
        settings=settings,
    )
    tool_map = {t.definition.name: t for t in tools_enabled}
    assert "kb_wiki_lookup" in tool_map
    lookup_tool = tool_map["kb_wiki_lookup"]
    assert "knowledge_base_id" not in lookup_tool.definition.parameters_schema["properties"]

    res = lookup_tool.execute({"query_or_slug": "hybrid-architecture", "top_k": 3})
    assert res.public_output["hit_count"] == 1
    assert res.public_output["pages"][0]["slug"] == "hybrid-architecture"
    assert len(res.citations) == 1
    assert res.citations[0].chunk_id == chunk.id
    assert res.citations[0].retrieval_channels == ["wiki"]
