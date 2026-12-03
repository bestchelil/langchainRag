"""健康检查路由：存活探针 /health/live 与就绪探针 /health/ready。"""

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import text

from backend.app.security import get_current_user
from backend.db.session import get_engine

router = APIRouter(tags=["health"])


@router.get("/health/live")
async def live() -> dict[str, str]:
    """存活探针：进程在跑即返回 ok，不依赖任何外部组件。"""
    return {"status": "ok"}


@router.get("/health/ready")
async def ready(response: Response) -> dict[str, str]:
    """浅就绪探针：仅校验数据库；不代表检索、模型或 worker 就绪。"""
    try:
        with get_engine().connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception:  # 探针需兜底任意数据库异常，不能把异常抛给调用方
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "unavailable", "database": "down"}
    return {"status": "ok", "database": "up"}


@router.get("/health/dependencies", dependencies=[Depends(get_current_user)])
def dependencies(response: Response) -> dict[str, object]:
    """认证后的核心依赖检查；不调用计费模型，worker 等待最多一秒。"""
    from celery import Celery
    from redis import Redis

    from backend.app.config import get_settings
    from backend.app.services.vector_store import count_chunks

    settings = get_settings()
    checks: dict[str, str] = {}
    try:
        with get_engine().connect() as conn:
            conn.execute(text("SELECT 1"))
        checks["database"] = "up"
    except Exception:
        checks["database"] = "down"
    try:
        with Redis.from_url(
            settings.celery_broker_url, socket_connect_timeout=1, socket_timeout=1
        ) as redis:
            redis.ping()
        checks["broker"] = "up"
    except Exception:
        checks["broker"] = "down"
    try:
        count_chunks(settings=settings)
        checks["vector_store"] = "up"
    except Exception:
        checks["vector_store"] = "down"
    try:
        app = Celery("health", broker=settings.celery_broker_url)
        app.conf.broker_connection_timeout = 1
        replies = app.control.inspect(timeout=1).ping()
        checks["worker"] = "up" if replies else "down"
        app.close()
    except Exception:
        checks["worker"] = "down"
    healthy = all(value == "up" for value in checks.values())
    if not healthy:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return {"status": "ok" if healthy else "unavailable", "checks": checks, "model": "not_probed"}
