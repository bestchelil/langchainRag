import logging

import uvicorn

import backend.app.core.celery_app  # noqa: F401 导入即 set_default()，供 shared_task 的 .delay() 使用
from backend.app.config import get_settings
from backend.app.factory import create_app
from backend.app.logging_config import setup_logging

settings = get_settings()
setup_logging(level=getattr(logging, settings.log_level.upper(), logging.INFO))
app = create_app()

if __name__ == "__main__":
    uvicorn.run(
        "main:app",
        host=settings.host,
        port=settings.port,
        reload=settings.reload,
        log_config=None,  # 关闭 uvicorn 自带日志配置，统一走 JSON
        timeout_graceful_shutdown=30,  # 优雅停机等待时间（秒）
    )
