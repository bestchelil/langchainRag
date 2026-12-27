"""应用工厂：组装中间件、异常处理、限流、CORS 与核心业务路由。"""

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from backend.app.api import (
    auth,
    channels,
    chat,
    connectors,
    graph,
    jobs,
    knowledge_bases,
    mcp_server,
    wiki,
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
        description="多知识库 RAG + Graph 知识平台 API",
        version="2.0.0",
        lifespan=lifespan,
    )

    limiter.enabled = bool(getattr(settings, "rate_limit_enabled", False))
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)  # type: ignore[bad-argument-type]

    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )
    # 这里添加的中间件  依次  AccessLogMiddleware（日志的记录文件） -> RequestIDMiddleware （请求ID的生成） -> MetricsMiddleware（指标监控）  # noqa: E501
    """
    中间件执行顺序：
    1. 注册顺序：A → B → C
    2. 请求阶段：C → B → A → app（先进内层）
    3. 响应阶段：app → A → B → C（逐层返回）

    执行结构类似栈（后进先出，LIFO）：

    middleware_stack = [
        C,
        B,
        A,
        app
    ]
    说明：
    - 最后注册的中间件最先处理请求。
    - 最先注册的中间件最先处理响应。
    - AccessLogMiddleware 包裹整个请求链路，可记录完整耗时及响应状态码。
    """  # noqa: E501
    app.add_middleware(AccessLogMiddleware)
    app.add_middleware(RequestIDMiddleware)
    app.add_middleware(MetricsMiddleware)

    # 注册全局异常处理器  在FastAPI 应用初始化时调用
    register_exception_handlers(app)

    app.add_route("/metrics", metrics)
    app.include_router(health_router)

    @app.get("/")
    async def root():
        return {
            "name": settings.app_name,
            "docs": "/docs",
            "message": "服务已启动",
        }

    app.include_router(auth.router, prefix=settings.api_prefix)
    app.include_router(knowledge_bases.router, prefix=settings.api_prefix)
    app.include_router(jobs.router, prefix=settings.api_prefix)
    app.include_router(connectors.router, prefix=settings.api_prefix)
    app.include_router(graph.router, prefix=settings.api_prefix)
    app.include_router(wiki.router, prefix=settings.api_prefix)
    app.include_router(chat.router, prefix=settings.api_prefix)
    app.include_router(mcp_server.router, prefix=settings.api_prefix)
    app.include_router(channels.router, prefix=settings.api_prefix)
    setup_telemetry(app, settings)
    return app
