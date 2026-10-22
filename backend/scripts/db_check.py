"""数据库连接与建表的本地体检脚本（需要真实 MySQL，不属于自动化测试）。

从项目根目录运行：python -m backend.scripts.db_check
"""

from httpx2 import get
from sqlalchemy import inspect, text
from sqlalchemy.util.deprecations import _warn_with_version

from backend.db.base import Base
from backend.db.models import PolicyDocument
from backend.db.session import get_engine, get_session_factory


def check_connection() -> None:
    with get_session_factory()() as session:
        # 测试连接
        assert session.execute(text("SELECT 1")).scalar_one() == 1
    print("MySQL 连接正常")


def check_table() -> None:
    engine = get_engine()
    Base.metadata.create_all(bind=engine)
    tables = inspect(engine).get_table_names()
    # assert 表示断言 用来在运行时做一次校验
    assert PolicyDocument.__tablename__ in tables, tables

    print(f"{PolicyDocument.__tablename__} 表存在")


def main() -> None:
    check_connection()
    check_table()


if __name__ == "__main__":
    main()
