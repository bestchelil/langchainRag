from fastapi import FastAPI

from backend.app.api import documents
from backend.app.config import get_settings


def create_app() -> FastAPI:
    settings = get_settings()

    app = FastAPI(
        title=settings.app_name,
        description="API Documentation",
        version="1.0.0",
    )

    @app.get("/")
    async def root():
        return {
            "name": "政务RAG",
            "docs": "/docs",
            "message": "服务已启动",
        }

    app.include_router(documents.router, prefix=settings.api_prefix)
    return app
