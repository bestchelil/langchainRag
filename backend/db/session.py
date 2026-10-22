from collections.abc import Generator

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from backend.app.config import get_settings


settings = get_settings()
engine: Engine = create_engine(
    settings.database_url,
    pool_pre_ping=True,
    pool_recycle=3600,
)
SessionLocal = sessionmaker[Session](bind=engine, expire_on_commit=False)


def get_db() -> Generator[Session, None, None]:
    """为每个请求提供独立数据库会话。"""
    with SessionLocal() as session:
        yield session
