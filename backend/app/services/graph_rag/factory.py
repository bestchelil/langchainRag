"""图谱存储后端工厂：默认返回 MySQLGraphStore，`NEO4J_ENABLE=true` 时切换 Neo4jGraphStore。"""

from __future__ import annotations

import logging
from threading import Lock
from typing import Any

from sqlalchemy.orm import Session

from backend.app.config import Settings, get_settings
from backend.app.services.graph_rag.neo4j_store import Neo4jGraphStore, build_neo4j_driver
from backend.app.services.graph_rag.store import MySQLGraphStore

logger = logging.getLogger(__name__)

_DRIVER_LOCK = Lock()
_CACHED_DRIVER: tuple[tuple[str, str, str], Any] | None = None


def get_graph_backend_name(settings: Settings | None = None) -> str:
    cfg = settings or get_settings()
    return "neo4j" if bool(getattr(cfg, "neo4j_enable", False)) else "mysql"


def _get_cached_neo4j_driver(settings: Settings) -> Any:
    global _CACHED_DRIVER
    key = (
        str(getattr(settings, "neo4j_uri", "") or "").strip(),
        str(getattr(settings, "neo4j_username", "") or "").strip(),
        str(getattr(settings, "neo4j_password", "") or ""),
    )
    if not key[0]:
        raise RuntimeError("NEO4J_ENABLE=true 但未配置 NEO4J_URI")
    with _DRIVER_LOCK:
        if _CACHED_DRIVER is not None and _CACHED_DRIVER[0] == key:
            return _CACHED_DRIVER[1]
        driver = build_neo4j_driver(uri=key[0], username=key[1], password=key[2])
        _CACHED_DRIVER = (key, driver)
        return driver


def get_graph_store(
    session: Session,
    settings: Settings | None = None,
    *,
    driver: Any = None,
) -> MySQLGraphStore | Neo4jGraphStore:
    """按配置创建图谱存储适配器；未开启 Neo4j 时始终返回 MySQLGraphStore。"""
    cfg = settings or get_settings()
    if bool(getattr(cfg, "neo4j_enable", False)):
        active_driver = driver if driver is not None else _get_cached_neo4j_driver(cfg)
        return Neo4jGraphStore(session=session, driver=active_driver)
    return MySQLGraphStore(session)
