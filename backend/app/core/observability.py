"""Prometheus 指标：HTTP 请求与 LLM 调用的计数/耗时，暴露在 /metrics。"""

import time

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    Counter,
    Histogram,
    generate_latest,
)
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# HTTP 指标：按方法/路径/状态码维度统计请求数与耗时。
HTTP_REQUESTS_TOTAL = Counter(
    "http_requests_total", "HTTP 请求总数", ["method", "path", "status"]
)
HTTP_REQUEST_DURATION = Histogram(
    "http_request_duration_seconds", "HTTP 请求耗时（秒）", ["method", "path"]
)

# LLM 指标：已在 qa/llm_adapter.py 的 LangChainLLMProvider 中接入埋点。
LLM_CALLS_TOTAL = Counter("llm_calls_total", "LLM 调用总数", ["model", "status"])
LLM_CALL_DURATION = Histogram(
    "llm_call_duration_seconds", "LLM 调用耗时（秒）", ["model"]
)


class MetricsMiddleware:
    """纯 ASGI 中间件：计时每个 HTTP 请求，并记录方法/路径/状态码。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        start = time.perf_counter()
        status_code = 0

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            duration = time.perf_counter() - start
            method = scope.get("method", "")
            route = scope.get("route")
            path = getattr(route, "path", None) or scope.get("path", "")
            HTTP_REQUESTS_TOTAL.labels(
                method=method, path=path, status=str(status_code)
            ).inc()
            HTTP_REQUEST_DURATION.labels(method=method, path=path).observe(duration)


async def metrics(request: Request) -> Response:
    """Prometheus 抓取端点，返回 text/plain 格式的指标文本。"""
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
