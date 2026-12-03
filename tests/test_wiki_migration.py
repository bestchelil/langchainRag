import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect


def test_additive_wiki_migration_upgrade_and_downgrade():
    path = Path(__file__).resolve().parents[1] / "migrations/versions/d4e5f6a7b8c9_wiki_pages.py"
    spec = importlib.util.spec_from_file_location("wiki_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        module.op = Operations(MigrationContext.configure(connection))
        module.upgrade()
        assert set(inspect(connection).get_table_names()) == {"wiki_page", "wiki_revision"}
        assert {item["name"] for item in inspect(connection).get_columns("wiki_page")} >= {
            "id", "knowledge_base_id", "slug", "version", "evidence_refs",
        }
        module.downgrade()
        assert inspect(connection).get_table_names() == []
    engine.dispose()
