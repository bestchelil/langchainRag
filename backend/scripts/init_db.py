"""初始化数据库：通过 Alembic 迁移建表，保证与迁移脚本历史一致。

从项目根目录运行：python -m backend.scripts.init_db
"""

from pathlib import Path

from alembic import command
from alembic.config import Config


def main() -> None:
    # alembic.ini 与 migrations/ 都位于项目根目录（backend/scripts 的上两级）。
    project_root = Path(__file__).resolve().parents[2]
    cfg = Config(str(project_root / "alembic.ini"))
    cfg.set_main_option("script_location", str(project_root / "migrations"))
    command.upgrade(cfg, "head")
    print("数据库迁移完成（alembic upgrade head）")


if __name__ == "__main__":
    main()
