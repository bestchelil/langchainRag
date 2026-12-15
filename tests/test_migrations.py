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
