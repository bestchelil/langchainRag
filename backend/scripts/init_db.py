from backend.db import models  # noqa: F401 - registers ORM models with Base.
from backend.db.base import Base
from backend.db.session import engine


def main() -> None:
    Base.metadata.create_all(bind=engine)
    print("数据库初始化完成")


if __name__ == "__main__":
    main()
