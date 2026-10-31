"""优雅停机生命周期：应用退出时释放数据库连接池等资源。"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from backend.db.session import get_engine


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """FastAPI 生命周期钩子：当前只在停机时 dispose 数据库引擎。"""
    yield
    # 只在引擎真正被创建过（连接池已建立）时才释放，
    # 避免测试等场景里无谓地触发 Settings 解析与新的引擎创建。
    if get_engine.cache_info().currsize:
        get_engine().dispose()
