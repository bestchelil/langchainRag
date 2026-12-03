"""应用工厂：组装中间件、异常处理、限流、CORS 与各业务路由。"""

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from backend.app.api import (
    ask,
    auth,
    channels,
    chat,
    chunks,
    connectors,
    documents,
    graph,
    knowledge_bases,
    mcp_server,
    wiki,
    wiki_pages,
)
from backend.app.config import get_settings
from backend.app.core.health import router as health_router
from backend.app.core.observability import MetricsMiddleware, metrics
from backend.app.core.shutdown import lifespan
from backend.app.core.telemetry import setup_telemetry
from backend.app.errors import register_exception_handlers
from backend.app.middleware import AccessLogMiddleware, RequestIDMiddleware
from backend.app.rate_limit import limiter


def create_app() -> FastAPI:
    settings = get_settings()

    app = FastAPI(
        title=settings.app_name,
        description="API Documentation",
        version="1.0.0",
        lifespan=lifespan,
    )

    # 限流器：必须在路由注册前挂到 app.state，slowapi 在请求时从这里取。
    app.state.limiter = limiter
    # slowapi 的 handler 签名与 Starlette 通用签名有差异，类型检查器会误报。
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)  # type: ignore[bad-argument-type]

    # CORS 白名单（为空则不放开跨域）。
    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    # 中间件
    app.add_middleware(AccessLogMiddleware)
    app.add_middleware(RequestIDMiddleware)
    # 指标中间件放在最外层（add_middleware 后添加者更靠外），统计包含其他中间件的完整耗时。
    app.add_middleware(MetricsMiddleware)
    register_exception_handlers(app)

    # 观测与运维端点（不挂 /api 前缀）。
    app.add_route("/metrics", metrics)
    app.include_router(health_router)

    @app.get("/")
    async def root():
        return {
            "name": settings.app_name,
            "docs": "/docs",
            "message": "服务已启动",
        }

    app.include_router(knowledge_bases.router, prefix=settings.api_prefix)
    app.include_router(graph.router, prefix=settings.api_prefix)
    app.include_router(wiki.router, prefix=settings.api_prefix)
    app.include_router(wiki_pages.router, prefix=settings.api_prefix)
    app.include_router(connectors.router, prefix=settings.api_prefix)
    app.include_router(chat.router, prefix=settings.api_prefix)
    app.include_router(channels.router, prefix=settings.api_prefix)
    app.include_router(mcp_server.router, prefix=settings.api_prefix)
    app.include_router(documents.router, prefix=settings.api_prefix)
    app.include_router(auth.router, prefix=settings.api_prefix)
    app.include_router(chunks.router, prefix=settings.api_prefix)
    app.include_router(ask.router, prefix=settings.api_prefix)
    setup_telemetry(app, settings)
    return app
