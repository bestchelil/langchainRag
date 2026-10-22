from collections.abc import Generator
from functools import lru_cache

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from backend.app.config import get_settings


@lru_cache
def get_engine() -> Engine:
    settings = get_settings()
    engine = create_engine(
        settings.database_url,
        pool_pre_ping=True,
        pool_recycle=3600,
    )
    if engine.dialect.name == "mysql":

        @event.listens_for(engine, "connect")
        def _set_utc(dbapi_connection, _connection_record) -> None:
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("SET time_zone = '+00:00'")
            finally:
                cursor.close()

    return engine

#获取 session
@lru_cache
def get_session_factory() -> sessionmaker[Session]:
    return sessionmaker[Session](bind=get_engine(), expire_on_commit=False)


def get_db() -> Generator[Session, None, None]:
    """为每个请求提供独立数据库会话。"""
    with get_session_factory()() as session:
        yield session
