"""本地 Docker MySQL 的连接与建表验证。

运行：uv run python -m tests.test_database
"""

from sqlalchemy import inspect, text

from backend.db.base import Base
from backend.db.models import PolicyDocument
from backend.db.session import SessionLocal, engine


def test_database_connection() -> None:
    with SessionLocal() as session:
        assert session.execute(text("SELECT 1")).scalar_one() == 1


def test_policy_document_table() -> None:
    Base.metadata.create_all(bind=engine)
    assert PolicyDocument.__tablename__ in inspect(engine).get_table_names()


if __name__ == "__main__":
    test_database_connection()
    test_policy_document_table()
    print("MySQL connection and policy_document table verified successfully.")
