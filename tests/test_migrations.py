"""Alembic 初始迁移脚本验证：在独立临时 SQLite 库上验证 upgrade head 与核心表完整性。"""

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

EXPECTED_CORE_TABLES = {
    "tenant",
    "user",
    "audit_log",
    "knowledge_base",
    "knowledge_base_member",
    "knowledge_source",
    "knowledge_chunk",
    "kg_entity",
    "kg_relation",
    "kg_entity_evidence",
    "kg_relation_evidence",
    "chat_session",
    "chat_message",
    "wiki_folder",
    "wiki_page",
    "wiki_page_revision",
    "wiki_page_evidence",
    "data_source_connector",
    "connector_sync_job",
    "mcp_api_token",
    "im_channel",
    "im_channel_session_map",
}


def test_alembic_upgrade_head_creates_all_core_tables(tmp_path: Path) -> None:
    db_file = tmp_path / "alembic_verify.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    root = Path(__file__).resolve().parents[1]

    cfg = Config(str(root / "alembic.ini"))
    cfg.set_main_option("script_location", str(root / "migrations"))
    cfg.set_main_option("sqlalchemy.url", db_url)

    command.upgrade(cfg, "head")

    engine = create_engine(db_url)
    try:
        tables = set(inspect(engine).get_table_names())
    finally:
        engine.dispose()

    missing = EXPECTED_CORE_TABLES - tables
    assert not missing, f"缺少核心表: {sorted(missing)}"
    assert "technical_document" not in tables
    assert "document_chunk" not in tables

    # 验证 Extension-3A 迁移降级与再次升级幂等可逆
    command.downgrade(cfg, "f3a1b9c2d4e5")
    engine = create_engine(db_url)
    try:
        after_downgrade = set(inspect(engine).get_table_names())
    finally:
        engine.dispose()
    assert "data_source_connector" not in after_downgrade
    assert "connector_sync_job" not in after_downgrade

    command.upgrade(cfg, "head")
    engine = create_engine(db_url)
    try:
        after_reupgrade = set(inspect(engine).get_table_names())
    finally:
        engine.dispose()
    assert {"data_source_connector", "connector_sync_job"}.issubset(after_reupgrade)
    assert {"mcp_api_token", "im_channel", "im_channel_session_map"}.issubset(after_reupgrade)

    command.downgrade(cfg, "a4c8d2e1f903")
    engine = create_engine(db_url)
    try:
        after_ext3c_downgrade = set(inspect(engine).get_table_names())
    finally:
        engine.dispose()
    assert "mcp_api_token" not in after_ext3c_downgrade
    assert "im_channel" not in after_ext3c_downgrade
    assert "im_channel_session_map" not in after_ext3c_downgrade

    command.upgrade(cfg, "head")
