from collections.abc import Generator
from functools import lru_cache

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from backend.app.config import get_settings


# 惰性创建 engine：@lru_cache 首次调用才读配置、建连接池。
# 千万别在 import 期建 engine——Celery prefork 会跨进程继承连接导致错误；
# 任务体里首次调用 get_session_factory()() 时才真正建池，天然安全（对应文档概念七·三）。
@lru_cache
def get_engine() -> Engine:
    settings = get_settings()
    engine = create_engine(
        settings.database_url,
        pool_pre_ping=True,
        pool_recycle=3600,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout=settings.db_pool_timeout,
    )
    # SQLAlchemy 的数据库引擎配置，作用是为每一个 MySQL 数据库连接强制设置时区为 UTC（协调世界时）
    if engine.dialect.name == "mysql":

        @event.listens_for(engine, "connect")
        def _set_utc(dbapi_connection, _connection_record) -> None:
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("SET time_zone = '+00:00'")
            finally:
                cursor.close()

    return engine


# 进程内缓存 sessionmaker（避免每次请求重建工厂）。
# worker 进程用它开「独立 session」：get_db 是 yield 依赖、只在请求生命周期内有效，
# 所以 Celery 任务体里要用 get_session_factory()() 自己开新 session（对应文档概念七·一）。
@lru_cache
def get_session_factory() -> sessionmaker[Session]:
    return sessionmaker[Session](bind=get_engine(), expire_on_commit=False)


def get_db() -> Generator[Session, None, None]:
    """为每个请求提供独立数据库会话。"""
    # 第一个括号获取 Session 工厂，第二个括号通过工厂创建 Session 实例。
    with get_session_factory()() as session:
        yield session
