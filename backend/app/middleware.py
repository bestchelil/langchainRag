import contextvars
import logging
import time
import uuid

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

"""
整体目标：给每个请求分配一个可追踪的 request_id，并输出带耗时、状态码的结构化访问日志。
"""

# 创建一个专用于访问日志的 logger
logger = logging.getLogger("backend.access")
# 定义一个请求级、并发安全的上下文变量，默认 "-"，用于在日志中标识当前请求
request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")


class RequestContextFilter(logging.Filter):
    """把当前请求的 request_id 注入到每一条日志记录。"""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id_var.get()
        return True


class RequestIDMiddleware(BaseHTTPMiddleware):
    """读取/生成 request_id，回写响应头 X-Request-ID。"""

    async def dispatch(self, request: Request, call_next):
        """
        生成 request_id 并注入到上下文变量中，确保在同一个请求的所有日志中都能获取到相同的 request_id
        :param
        call_next: 下一个中间件或最终的请求处理函数
        """
        request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex
        token = request_id_var.set(request_id)
        try:
            response = await call_next(request)
        finally:
            request_id_var.reset(token)
        response.headers["X-Request-ID"] = request_id
        return response


class AccessLogMiddleware(BaseHTTPMiddleware):
    """结构化访问日志：method / path / status / duration_ms + request_id。"""

    async def dispatch(self, request: Request, call_next):
        start = time.perf_counter()
        response = await call_next(request)
        duration_ms = round((time.perf_counter() - start) * 1000, 2)
        logger.info(
            "%s %s %s",
            request.method,
            request.url.path,
            response.status_code,
            extra={
                "method": request.method,
                "path": request.url.path,
                "status": response.status_code,
                "duration_ms": duration_ms,
            },
        )
        return response
