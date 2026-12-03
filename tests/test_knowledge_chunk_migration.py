import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect


def test_isolated_chunk_migration_upgrade_and_downgrade():
    root = Path(__file__).resolve().parents[1] / "migrations" / "versions"
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        operations = Operations(MigrationContext.configure(connection))
        modules = []
        for name in ("e6f7a8b9c0d1_knowledge_base", "f7a8b9c0d1e2_knowledge_chunk"):
            spec = importlib.util.spec_from_file_location(name, root / f"{name}.py")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            module.op = operations
            module.upgrade()
            modules.append(module)
        assert "knowledge_chunk" in inspect(connection).get_table_names()
        assert inspect(connection).get_foreign_keys("knowledge_chunk")[0]["referred_table"] == (
            "knowledge_source"
        )
        for module in reversed(modules):
            module.downgrade()
        assert inspect(connection).get_table_names() == []
    engine.dispose()
