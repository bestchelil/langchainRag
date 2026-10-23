"""全局异常处理器：统一把 HTTP 异常、参数校验失败、未捕获异常转换为 ApiResponse 信封。"""

import logging

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from backend.app.schema import ApiResponse

logger = logging.getLogger("backend.errors")


def register_exception_handlers(app: FastAPI) -> None:
    """把三类异常处理器挂到 app 上：HTTP 异常 / 参数校验失败 / 未捕获异常。"""

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        """HTTP 异常（404/401 等）：用原始状态码与异常 detail 包装成信封。"""
        return JSONResponse(
            status_code=exc.status_code,
            content=ApiResponse(
                code=exc.status_code, message=str(exc.detail), data=None
            ).model_dump(),
        )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        """请求参数校验失败（422）：把 pydantic 的错误详情列表放进 data。"""
        return JSONResponse(
            status_code=422,
            content=ApiResponse(
                code=422,
                message="请求参数校验失败",
                data=jsonable_encoder(exc.errors()),
            ).model_dump(),
        )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        """兜底异常（500）：记录完整堆栈，对外只暴露通用错误信息。"""
        logger.exception("未处理异常", exc_info=exc)
        return JSONResponse(
            status_code=500,
            content=ApiResponse(code=500, message="服务器内部错误", data=None).model_dump(),
        )
