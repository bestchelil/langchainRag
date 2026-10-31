"""健康检查路由：存活探针 /health/live 与就绪探针 /health/ready。"""

from fastapi import APIRouter, Response, status
from sqlalchemy import text

from backend.db.session import get_engine

router = APIRouter(tags=["health"])


@router.get("/health/live")
async def live() -> dict[str, str]:
    """存活探针：进程在跑即返回 ok，不依赖任何外部组件。"""
    return {"status": "ok"}


@router.get("/health/ready")
async def ready(response: Response) -> dict[str, str]:
    """就绪探针：校验数据库可连通（SELECT 1），失败返回 503。"""
    try:
        with get_engine().connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception:  # 探针需兜底任意数据库异常，不能把异常抛给调用方
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "unavailable", "database": "down"}
    return {"status": "ok", "database": "up"}
