"""Alembic 迁移环境：目标元数据用 Base.metadata，连接串从 Settings/环境变量读取。

生成基线时可用 DATABASE_URL 环境变量临时指向一个空库（见 phase2-data-guide.md §1.4）：
    DATABASE_URL=sqlite:///./_baseline.db alembic revision --autogenerate -m baseline
"""

import os
from logging.config import fileConfig

from sqlalchemy import engine_from_config, pool

from alembic import context

from backend.app.config import get_settings
from backend.db import (  # noqa: F401  # 注册 ORM 模型
    chat_models,
    connector_models,
    graph_models,
    knowledge_models,
    models,
    wiki_models,
)
from backend.db.base import Base

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# autogenerate 对比的目标元数据：项目里所有 ORM 模型的集合。
target_metadata = Base.metadata


def _database_url() -> str:
    """连接串：DATABASE_URL 环境变量优先（生成基线时临时指向空库），否则读 Settings。"""
    return os.environ.get("DATABASE_URL") or get_settings().database_url


def run_migrations_offline() -> None:
    """离线模式：只渲染 SQL，不真正连库。"""
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """在线模式：建立连接并执行迁移。"""
    configuration = config.get_section(config.config_ini_section, {})
    # alembic.ini 里 sqlalchemy.url 留空，真正连接串在这里注入，避免密钥写进 ini。
    configuration["sqlalchemy.url"] = _database_url()
    connectable = engine_from_config(
        configuration,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
