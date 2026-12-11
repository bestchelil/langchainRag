"""公共 Pydantic 响应基类与基础鉴权 Schema。"""

from typing import Generic, TypeVar

from pydantic import BaseModel, ConfigDict

T = TypeVar("T")


class APIModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ORMModel(APIModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")


class ApiResponse(APIModel, Generic[T]):
    """统一响应 envelope：code=0 表示成功；非 0 为错误码。"""

    code: int = 0
    message: str = "success"
    data: T | None = None


class TokenOut(APIModel):
    """登录接口返回的访问令牌。"""

    access_token: str
    token_type: str = "bearer"
