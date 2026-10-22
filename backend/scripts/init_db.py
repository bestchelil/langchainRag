from backend.db import models  # noqa: F401 - registers ORM models with Base.
from backend.db.base import Base
from backend.db.session import get_engine


def main() -> None:
    Base.metadata.create_all(bind=get_engine())
    print("数据库初始化完成")


if __name__ == "__main__":
    main()
