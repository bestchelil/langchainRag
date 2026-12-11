"""健康检查路由：存活探针 /health/live、就绪探针 /health/ready 与依赖探针 /health/dependencies。"""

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
    """浅就绪探针：仅校验数据库。"""
    try:
        with get_engine().connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "unavailable", "database": "down"}
    return {"status": "ok", "database": "up"}


@router.get("/health/dependencies", dependencies=[Depends(get_current_user)])
def dependencies(response: Response) -> dict[str, object]:
    """认证后的核心依赖检查；不调用计费模型，worker 等待最多一秒。"""
    from celery import Celery
    from pymilvus import MilvusClient
    from redis import Redis

    from backend.app.config import get_settings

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

    milvus_uri = settings.isolated_milvus_uri.strip() or settings.milvus_uri.strip()
    if milvus_uri:
        try:
            client = MilvusClient(uri=milvus_uri)
            client.list_collections()
            checks["vector_store"] = "up"
        except Exception:
            checks["vector_store"] = "down"
    else:
        checks["vector_store"] = "unconfigured"

    try:
        app = Celery("health", broker=settings.celery_broker_url)
        app.conf.broker_connection_timeout = 1
        replies = app.control.inspect(timeout=1).ping()
        checks["worker"] = "up" if replies else "down"
        app.close()
    except Exception:
        checks["worker"] = "down"

    healthy = all(value in {"up", "unconfigured"} for value in checks.values())
    if not healthy:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return {"status": "ok" if healthy else "unavailable", "checks": checks, "model": "not_probed"}
