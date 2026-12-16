"""Extension-3B 离线测试：S3Connector、NotionConnector、Cron 定时巡检调度与 API 校验。"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.services.connectors import (
    ConnectorSecurityError,
    NotionConnector,
    S3Connector,
    S3ListPage,
    S3ObjectInfo,
    blocks_to_markdown,
    cron_matches,
    dispatch_scheduled_connector_syncs,
    sync_connector,
    validate_cron_expr,
)
from backend.app.services.connectors import tasks as connector_tasks
from backend.db.connector_models import ConnectorSyncJob, DataSourceConnector
from backend.db.knowledge_models import KbRole, KnowledgeBase, KnowledgeBaseMember, KnowledgeSource
from tests.conftest import make_test_settings


def test_cron_validation_and_matching() -> None:
    assert validate_cron_expr("  */15   9-17  *  *  1-5 ") == "*/15 9-17 * * 1-5"
    for bad in ("* * *", "60 * * * *", "* 25 * * *", "* * * * 8", "*/0 * * * *", "abc * * * *"):
        with pytest.raises(ValueError):
            validate_cron_expr(bad)

    # 2026-12-16 是周三 (weekday=2 -> cron_dow=3)
    dt_match = datetime(2026, 12, 16, 10, 30, tzinfo=UTC)
    dt_miss_min = datetime(2026, 12, 16, 10, 31, tzinfo=UTC)
    dt_miss_dow = datetime(2026, 12, 19, 10, 30, tzinfo=UTC)  # Saturday
    assert cron_matches("*/15 9-17 * * 1-5", dt_match) is True
    assert cron_matches("*/15 9-17 * * 1-5", dt_miss_min) is False
    assert cron_matches("*/15 9-17 * * 1-5", dt_miss_dow) is False
    assert cron_matches("30 10 * * 0", datetime(2026, 12, 20, 10, 30, tzinfo=UTC)) is True


def test_s3_connector_incremental_etag_and_endpoint_security(
    db_session: Session, tmp_path: Path
) -> None:
    settings_strict = make_test_settings(kb_asset_dir=tmp_path / "kb_assets")
    with pytest.raises(ConnectorSecurityError):
        S3Connector.validate_config(
            {"bucket": "b", "endpoint_url": "http://127.0.0.1:9000"},
            {},
            settings=settings_strict,
        )

    # 开启私有内网 MinIO 开关后放行私有地址，但仍拦截云元数据
    settings_minio = make_test_settings(
        kb_asset_dir=tmp_path / "kb_assets",
        connector_s3_allow_private_endpoints=True,
    )
    with pytest.raises(ConnectorSecurityError):
        S3Connector.validate_config(
            {"bucket": "b", "endpoint_url": "http://169.254.169.254"},
            {},
            settings=settings_minio,
        )

    state: dict[str, tuple[str, bytes]] = {
        "docs/a.md": ('"etag-a1"', b"# S3 A\n\nFirst version."),
        "docs/b.txt": ('"etag-b1"', b"S3 B content."),
        "docs/ignore.exe": ('"etag-exe"', b"binary"),
    }
    get_calls: list[str] = []

    class _FakeS3Transport:
        def list_objects_v2(
            self, *, bucket: str, prefix: str, continuation_token: str | None = None
        ):
            del bucket, prefix, continuation_token
            objs = [
                S3ObjectInfo(key=k, etag=v[0].strip('"'), size=len(v[1]))
                for k, v in sorted(state.items())
            ]
            return S3ListPage(objects=objs, next_continuation_token=None)

        def get_object(self, *, bucket: str, key: str) -> bytes:
            del bucket
            get_calls.append(key)
            return state[key][1]

    kb = KnowledgeBase(name="S3 KB", created_by="u1")
    db_session.add(kb)
    db_session.flush()
    conn = DataSourceConnector(
        knowledge_base_id=kb.id,
        connector_type="s3",
        name="MinIO Docs",
        config_json={"bucket": "kb-bucket", "prefix": "docs/", "endpoint_url": "http://minio:9000"},
    )
    db_session.add(conn)
    db_session.commit()

    provider = S3Connector(
        conn.config_json,
        {"access_key_id": "ak", "secret_access_key": "sk"},
        settings=settings_minio,
        transport=_FakeS3Transport(),
    )
    j1 = sync_connector(db_session, connector=conn, provider=provider, settings=settings_minio)
    assert j1.status == "success"
    assert (j1.added_count, j1.skipped_count) == (2, 0)
    assert sorted(get_calls) == ["docs/a.md", "docs/b.txt"]

    # 第二轮 ETag 未变，不触发 get_object 且不误删
    get_calls.clear()
    j2 = sync_connector(db_session, connector=conn, provider=provider, settings=settings_minio)
    assert j2.status == "success"
    assert (j2.added_count, j2.skipped_count, j2.deleted_count) == (0, 2, 0)
    assert get_calls == []

    # 第三轮 a.md ETag 变更、b.txt 删除
    state["docs/a.md"] = ('"etag-a2"', b"# S3 A\n\nUpdated version 2.")
    del state["docs/b.txt"]
    j3 = sync_connector(db_session, connector=conn, provider=provider, settings=settings_minio)
    assert j3.status == "success"
    assert (j3.updated_count, j3.deleted_count) == (1, 1)
    assert get_calls == ["docs/a.md"]


def test_notion_connector_markdown_and_incremental_sync(
    db_session: Session, tmp_path: Path
) -> None:
    settings = make_test_settings(kb_asset_dir=tmp_path / "kb_assets")
    pages_data = {
        "p1": {
            "id": "p1",
            "last_edited_time": "2026-12-16T10:00:00Z",
            "properties": {"title": {"type": "title", "title": [{"plain_text": "架构规范"}]}},
        },
        "p2": {
            "id": "p2",
            "last_edited_time": "2026-12-16T10:00:00Z",
            "properties": {"title": {"type": "title", "title": [{"plain_text": "运维手册"}]}},
        },
    }
    blocks_data = {
        "p1": [
            {"id": "b1", "type": "heading_2", "heading_2": {"rich_text": [{"plain_text": "总览"}]}},
            {
                "id": "b2",
                "type": "bulleted_list_item",
                "bulleted_list_item": {"rich_text": [{"plain_text": "支持增量同步"}]},
                "has_children": True,
            },
        ],
        "b2": [
            {
                "id": "b2_1",
                "type": "paragraph",
                "paragraph": {"rich_text": [{"plain_text": "子说明"}]},
            }
        ],
        "p2": [
            {
                "id": "b3",
                "type": "code",
                "code": {"language": "bash", "rich_text": [{"plain_text": "echo ok"}]},
            }
        ],
    }
    block_calls: list[str] = []

    class _FakeNotionTransport:
        def search_pages(self, *, start_cursor: str | None = None):
            del start_cursor
            return {"results": list(pages_data.values()), "has_more": False}

        def query_database(self, *, database_id: str, start_cursor: str | None = None):
            del database_id, start_cursor
            return {"results": [], "has_more": False}

        def get_page(self, *, page_id: str):
            return pages_data[page_id]

        def get_block_children(self, *, block_id: str, start_cursor: str | None = None):
            del start_cursor
            block_calls.append(block_id)
            return {"results": blocks_data.get(block_id, []), "has_more": False}

    md_preview = blocks_to_markdown(blocks_data["p1"])
    assert "## 总览" in md_preview

    kb = KnowledgeBase(name="Notion KB", created_by="u1")
    db_session.add(kb)
    db_session.flush()
    conn = DataSourceConnector(
        knowledge_base_id=kb.id,
        connector_type="notion",
        name="Notion 知识库",
        config_json={},
    )
    db_session.add(conn)
    db_session.commit()

    provider = NotionConnector(
        {},
        {"integration_token": "secret_notion_123"},
        settings=settings,
        transport=_FakeNotionTransport(),
    )
    j1 = sync_connector(db_session, connector=conn, provider=provider, settings=settings)
    assert j1.status == "success"
    assert j1.added_count == 2

    # 第二轮 last_edited_time 未变，跳过 Block 拉取
    block_calls.clear()
    j2 = sync_connector(db_session, connector=conn, provider=provider, settings=settings)
    assert j2.skipped_count == 2
    assert block_calls == []

    # 第三轮 p1 更新时间与正文内容均变化 -> 触发重新解析入库
    pages_data["p1"]["last_edited_time"] = "2026-12-16T11:00:00Z"
    blocks_data["p1"].append(
        {
            "id": "b1_new",
            "type": "paragraph",
            "paragraph": {"rich_text": [{"plain_text": "新增修订说明内容。"}]},
        }
    )
    j3 = sync_connector(db_session, connector=conn, provider=provider, settings=settings)
    assert (j3.updated_count, j3.skipped_count) == (1, 1)
    src_p1 = db_session.scalar(
        select(KnowledgeSource).where(
            KnowledgeSource.connector_id == conn.id,
            KnowledgeSource.external_id == "p1",
        )
    )
    assert src_p1 is not None and src_p1.filename == "架构规范.md"


def test_scheduled_dispatch_and_api_cron_validation(
    client: TestClient,
    db_session: Session,
    user_factory,
    tenant_factory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant = tenant_factory("ext3b-tenant")
    owner, owner_h = user_factory("ext3b_owner", tenant_id=tenant.id)
    kb = KnowledgeBase(name="Ext3B API KB", created_by=owner.id, tenant_id=tenant.id)
    db_session.add(kb)
    db_session.flush()
    db_session.add(
        KnowledgeBaseMember(knowledge_base_id=kb.id, user_id=owner.id, role=KbRole.owner)
    )
    db_session.commit()

    test_settings = make_test_settings(
        kb_asset_dir=tmp_path / "kb_assets",
        connector_secret_key="ext3b-secret",
    )
    from backend.app.api import connectors as connectors_api

    client.app.dependency_overrides[connectors_api.get_settings] = lambda: test_settings  # type: ignore[attr-defined]
    monkeypatch.setattr(connector_tasks, "get_settings", lambda: test_settings)
    monkeypatch.setattr(
        connector_tasks,
        "get_session_factory",
        lambda: lambda: Session(bind=db_session.get_bind()),
    )

    base = f"/api/knowledge-bases/{kb.id}/connectors"

    # 非法 cron_expr 返回 422
    r_bad_cron = client.post(
        base,
        headers=owner_h,
        json={
            "connector_type": "notion",
            "name": "Notion",
            "config": {},
            "secrets": {"integration_token": "secret_123456"},
            "cron_expr": "bad cron",
        },
    )
    assert r_bad_cron.status_code == 422

    # 合法 S3 与 Notion 创建成功且凭据脱敏
    r_s3 = client.post(
        base,
        headers=owner_h,
        json={
            "connector_type": "s3",
            "name": "AWS Docs",
            "config": {"bucket": "my-docs", "region": "us-east-1"},
            "secrets": {"access_key_id": "AKIA123456", "secret_access_key": "SEC987654"},
            "cron_expr": "0 * * * *",
        },
    )
    assert r_s3.status_code == 201
    assert r_s3.json()["secrets_masked"]["access_key_id"] == "****3456"
    assert r_s3.json()["cron_expr"] == "0 * * * *"

    # 定时巡检调度：命中 0 * * * * 创建 scheduled 任务并防同分钟重复触发
    dispatched_ids: list[str] = []
    monkeypatch.setattr(
        connector_tasks.sync_connector_task,
        "delay",
        lambda kb_id, cid, jid: dispatched_ids.append(jid),
    )
    now_iso = datetime.now(UTC).replace(minute=0, second=5, microsecond=0).isoformat()
    res1 = dispatch_scheduled_connector_syncs(now_iso=now_iso)
    assert res1["dispatched"] == 1
    assert len(dispatched_ids) == 1

    # 同分钟再次巡检应被 pending/同分钟防重入拦截
    res2 = dispatch_scheduled_connector_syncs(now_iso=now_iso)
    assert res2["dispatched"] == 0
    jobs = list(
        db_session.scalars(
            select(ConnectorSyncJob).where(ConnectorSyncJob.connector_id == r_s3.json()["id"])
        ).all()
    )
    assert len(jobs) == 1 and jobs[0].trigger_type == "scheduled"
