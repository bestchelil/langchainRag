"""数据库连接与建表的本地体检脚本（需要真实 MySQL，不属于自动化测试）。

从项目根目录运行：python -m backend.scripts.db_check
"""

from sqlalchemy import inspect, text

from backend.db.chat_models import ChatSession
from backend.db.graph_models import KgEntity
from backend.db.knowledge_models import KnowledgeBase, KnowledgeSource
from backend.db.models import User
from backend.db.session import get_engine, get_session_factory


def check_connection() -> None:
    with get_session_factory()() as session:
        assert session.execute(text("SELECT 1")).scalar_one() == 1
    print("MySQL 连接正常")


def check_table() -> None:
    engine = get_engine()
    tables = set(inspect(engine).get_table_names())
    required = [
        User.__tablename__,
        KnowledgeBase.__tablename__,
        KnowledgeSource.__tablename__,
        KgEntity.__tablename__,
        ChatSession.__tablename__,
    ]
    for table in required:
        assert table in tables, f"缺少核心表 {table}，现有表: {sorted(tables)}"
    print(f"核心表校验通过: {', '.join(required)}")


def main() -> None:
    check_connection()
    check_table()


if __name__ == "__main__":
    main()
