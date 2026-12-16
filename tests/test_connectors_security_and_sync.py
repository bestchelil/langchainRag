"""Extension-3A 连接器安全边界、凭据加密与增量同步单元测试（100% 离线）。"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.services.connectors import (
    ConnectorBusyError,
    ConnectorCryptoError,
    ConnectorFetchError,
    ConnectorSecurityError,
    LocalDirConnector,
    WebCrawlConnector,
    WebFetchResponse,
    connector_lock,
    decrypt_secrets,
    encrypt_secrets,
    mask_secrets,
    merge_secrets_update,
    sync_connector,
    validate_local_dir_path,
    validate_safe_public_url,
)
from backend.db.connector_models import DataSourceConnector
from backend.db.knowledge_models import KnowledgeBase, KnowledgeChunk, KnowledgeSource
from backend.db.wiki_models import WikiPage, WikiPageEvidence
from tests.conftest import make_test_settings


def _conn_settings(tmp_path: Path, allowed_roots: list[Path] | None = None):
    roots = [str(r) for r in (allowed_roots or [tmp_path / "allowed"])]
    return make_test_settings(
        kb_asset_dir=tmp_path / "kb_assets",
        connector_secret_key="unit-test-connector-secret-key",
        connector_local_allowed_roots=roots,
    )


def test_secret_encrypt_decrypt_mask_and_merge(tmp_path: Path) -> None:
    settings = _conn_settings(tmp_path)
    raw = {"bearer_token": "tok_live_12345678", "headers": {"X-Api-Key": "abcd"}}
    token = encrypt_secrets(raw, settings=settings)
    assert token is not None
    assert token.startswith("enc:v1:")
    assert "12345678" not in token

    assert decrypt_secrets(token, settings=settings) == raw
    assert decrypt_secrets(None, settings=settings) == {}
    assert encrypt_secrets({}, settings=settings) is None

    # 篡改密文应拒绝
    tampered = token[:-2] + ("AA" if token[-2:] != "AA" else "BB")
    with pytest.raises(ConnectorCryptoError):
        decrypt_secrets(tampered, settings=settings)

    masked = mask_secrets(raw)
    assert masked == {"bearer_token": "****5678", "headers": {"X-Api-Key": "****"}}

    # 掩码保留、新值覆盖、clear_keys 清除
    merged = merge_secrets_update(
        raw,
        {"bearer_token": "****5678", "headers": {"X-Api-Key": "new-key-9999"}},
        clear_keys=[],
    )
    assert merged["bearer_token"] == "tok_live_12345678"
    assert merged["headers"]["X-Api-Key"] == "new-key-9999"

    cleared = merge_secrets_update(merged, None, clear_keys=["bearer_token"])
    assert "bearer_token" not in cleared
    assert cleared["headers"]["X-Api-Key"] == "new-key-9999"


def test_local_dir_sandbox_blocks_traversal_and_symlinks(tmp_path: Path) -> None:
    allowed = tmp_path / "allowed"
    outside = tmp_path / "outside"
    allowed.mkdir()
    outside.mkdir()
    (outside / "secret.txt").write_text("top-secret", encoding="utf-8")
    (allowed / "ok.md").write_text("# Allowed\n\nSafe content", encoding="utf-8")

    settings = _conn_settings(tmp_path, [allowed])

    with pytest.raises(ConnectorSecurityError):
        validate_local_dir_path("../outside", settings=settings)
    with pytest.raises(ConnectorSecurityError):
        validate_local_dir_path(str(outside), settings=settings)

    resolved = validate_local_dir_path(str(allowed), settings=settings)
    assert resolved == allowed.resolve()

    # 尝试创建指向外部的软链接（若当前 Windows 权限允许）
    link_path = allowed / "escape.md"
    try:
        link_path.symlink_to(outside / "secret.txt")
    except OSError:
        pass

    provider = LocalDirConnector({"path": str(allowed)}, settings=settings)
    res = provider.fetch_items()
    assert [it.external_id for it in res.items] == ["ok.md"]


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://127.0.0.1/admin",
        "http://10.0.0.8/internal",
        "http://172.16.0.1/metrics",
        "http://192.168.1.1/",
        "http://169.254.169.254/latest/meta-data/",
        "http://100.64.0.1/cgnat",
        "http://[::1]/loopback",
        "http://[::ffff:127.0.0.1]/mapped",
        "http://localhost:8000/health",
        "http://svc.internal/api",
        "ftp://example.com/file.txt",
        "https://user:pass@example.com/doc",
    ],
)
def test_ssrf_blocks_non_public_and_unsafe_urls(bad_url: str) -> None:
    with pytest.raises(ConnectorSecurityError):
        validate_safe_public_url(bad_url, resolve_dns=False)


def test_ssrf_blocks_dns_resolving_to_private_ip(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "backend.app.services.connectors.security.socket.getaddrinfo",
        lambda host, port, type=0: [(2, 1, 6, "", ("10.20.30.40", 443))],
    )
    with pytest.raises(ConnectorSecurityError):
        validate_safe_public_url("https://rebind.example.com/docs", resolve_dns=True)


def test_web_crawl_redirect_ssrf_and_etag_304_sync(tmp_path: Path) -> None:
    settings = _conn_settings(tmp_path)

    def _redirect_to_metadata(url: str, headers: dict[str, str], timeout: int) -> WebFetchResponse:
        del headers, timeout
        return WebFetchResponse(
            status_code=302,
            headers={"location": "http://169.254.169.254/latest/meta-data/"},
            body=b"",
            final_url=url,
        )

    conn_bad = WebCrawlConnector(
        {"urls": ["https://docs.example.com/start"]},
        settings=settings,
        fetcher=_redirect_to_metadata,
        resolve_dns=False,
    )
    with pytest.raises(ConnectorFetchError):
        conn_bad.fetch_items()

    # 正常抓取 + 深度 1 + 第二轮 304 Not Modified 不误删
    calls: list[tuple[str, dict[str, str]]] = []
    round_num = {"n": 1}

    def _ok_fetcher(url: str, headers: dict[str, str], timeout: int) -> WebFetchResponse:
        del timeout
        calls.append((url, dict(headers)))
        if round_num["n"] == 2 and headers.get("If-None-Match") == '"v1"':
            return WebFetchResponse(status_code=304, headers={}, body=b"", final_url=url)
        if url.endswith("/start"):
            return WebFetchResponse(
                status_code=200,
                headers={"content-type": "text/html", "etag": '"v1"'},
                body=b'<html><body><a href="/guide">Guide</a><p>Start Page</p></body></html>',
                final_url=url,
            )
        return WebFetchResponse(
            status_code=200,
            headers={"content-type": "text/markdown", "etag": '"g1"'},
            body=b"# Guide\n\nDetailed guide content.",
            final_url=url,
        )

    conn_ok = WebCrawlConnector(
        {"urls": ["https://docs.example.com/start"], "max_depth": 1, "max_pages": 5},
        {"bearer_token": "sec-abc"},
        settings=settings,
        fetcher=_ok_fetcher,
        resolve_dns=False,
    )
    r1 = conn_ok.fetch_items()
    assert len(r1.items) == 2
    assert calls[0][1]["Authorization"] == "Bearer sec-abc"

    round_num["n"] = 2
    r2 = conn_ok.fetch_items(cursor=r1.new_cursor)
    assert "https://docs.example.com/start" in r2.skipped_unchanged_ids


def test_local_dir_incremental_add_update_swap_collision_delete_and_wiki_stale(
    db_session: Session, tmp_path: Path
) -> None:
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    settings = _conn_settings(tmp_path, [allowed])

    kb = KnowledgeBase(name="Connector Sync KB", created_by="u1")
    db_session.add(kb)
    db_session.flush()
    connector = DataSourceConnector(
        knowledge_base_id=kb.id,
        connector_type="local_dir",
        name="本地文档",
        config_json={"path": str(allowed), "extensions": [".md", ".txt"], "recursive": True},
    )
    db_session.add(connector)
    db_session.commit()

    (allowed / "a.md").write_text("# Doc A\n\nAlpha version 1.", encoding="utf-8")
    (allowed / "b.md").write_text("# Doc B\n\nBeta version 1.", encoding="utf-8")
    provider = LocalDirConnector({"path": str(allowed)}, settings=settings)

    # 1. 首次全量同步
    j1 = sync_connector(db_session, connector=connector, provider=provider, settings=settings)
    assert j1.status == "success"
    assert (j1.added_count, j1.updated_count, j1.deleted_count) == (2, 0, 0)

    src_a = db_session.scalar(
        select(KnowledgeSource).where(
            KnowledgeSource.connector_id == connector.id,
            KnowledgeSource.external_id == "a.md",
        )
    )
    assert src_a is not None and src_a.status == "ready"
    assert src_a.source_type == "local_dir"

    # 绑定一个 WikiPageEvidence，验证更新与删除会标脏 Wiki
    page = WikiPage(
        knowledge_base_id=kb.id,
        slug="doc-a",
        title="Doc A",
        content="Wiki content",
        status="published",
        aliases=[],
        in_links=[],
        out_links=[],
        category_path=[],
    )
    db_session.add(page)
    db_session.flush()
    chunk_a = db_session.scalar(
        select(KnowledgeChunk).where(KnowledgeChunk.source_id == src_a.id).limit(1)
    )
    assert chunk_a is not None
    db_session.add(
        WikiPageEvidence(
            knowledge_base_id=kb.id,
            page_id=page.id,
            source_id=src_a.id,
            chunk_id=chunk_a.id,
        )
    )
    db_session.commit()

    # 2. 幂等重跑
    j2 = sync_connector(db_session, connector=connector, provider=provider, settings=settings)
    assert (j2.added_count, j2.updated_count, j2.skipped_count) == (0, 0, 2)

    # 3. 修改 a.md 内容 -> 触发更新与 Wiki 标脏
    (allowed / "a.md").write_text("# Doc A\n\nAlpha version 2 updated.", encoding="utf-8")
    j3 = sync_connector(db_session, connector=connector, provider=provider, settings=settings)
    assert j3.status == "success"
    assert (j3.added_count, j3.updated_count, j3.skipped_count) == (0, 1, 1)
    db_session.refresh(page)
    assert page.status == "stale"

    # 4. a.md 与 b.md 互换内容 -> 不应触发 uq_kb_source_hash 冲突
    a_text = (allowed / "a.md").read_text(encoding="utf-8")
    b_text = (allowed / "b.md").read_text(encoding="utf-8")
    (allowed / "a.md").write_text(b_text, encoding="utf-8")
    (allowed / "b.md").write_text(a_text, encoding="utf-8")
    j4 = sync_connector(db_session, connector=connector, provider=provider, settings=settings)
    assert j4.status == "success"
    assert j4.failed_count == 0

    # 5. 删除 b.md -> 调用 delete_kb_source 彻底清理
    (allowed / "b.md").unlink()
    j5 = sync_connector(db_session, connector=connector, provider=provider, settings=settings)
    assert j5.status == "success"
    assert j5.deleted_count == 1
    rem_b = db_session.scalar(
        select(KnowledgeSource).where(
            KnowledgeSource.connector_id == connector.id,
            KnowledgeSource.external_id == "b.md",
        )
    )
    assert rem_b is None

    # 6. 并发锁保护
    with connector_lock(db_session, connector.id):
        with pytest.raises(ConnectorBusyError):
            sync_connector(db_session, connector=connector, provider=provider, settings=settings)

    # 7. 外部源异常不应破坏已有 ready 来源
    failing_provider = SimpleNamespace(
        connector_type="local_dir",
        fetch_items=lambda cursor=None: (_ for _ in ()).throw(RuntimeError("upstream down")),
    )
    j6 = sync_connector(
        db_session,
        connector=connector,
        provider=failing_provider,  # type: ignore[arg-type]
        settings=settings,
    )
    assert j6.status == "failed"
    cur_src_a = db_session.scalar(
        select(KnowledgeSource).where(
            KnowledgeSource.connector_id == connector.id,
            KnowledgeSource.external_id == "a.md",
        )
    )
    assert cur_src_a is not None and cur_src_a.status == "ready"
    assert (
        db_session.scalar(
            select(KnowledgeChunk.id).where(KnowledgeChunk.source_id == cur_src_a.id).limit(1)
        )
        is not None
    )
