import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect


def test_knowledge_base_migration_is_additive_and_reversible():
    path = (Path(__file__).resolve().parents[1]
            / "migrations/versions/e6f7a8b9c0d1_knowledge_base.py")
    spec = importlib.util.spec_from_file_location("knowledge_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        module.op = Operations(MigrationContext.configure(connection))
        module.upgrade()
        assert set(inspect(connection).get_table_names()) == {"knowledge_base", "knowledge_source"}
        foreign_keys = inspect(connection).get_foreign_keys("knowledge_source")
        assert foreign_keys[0]["referred_table"] == "knowledge_base"
        module.downgrade()
        assert inspect(connection).get_table_names() == []
    engine.dispose()
