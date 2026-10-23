from datetime import UTC, date, datetime
from typing import Generic, TypeVar

from pydantic import BaseModel, ConfigDict, field_serializer

# 定义一个泛型类型变量 T
T = TypeVar("T")


class APIModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ORMModel(APIModel):
    # from_attributes  支持ORM对象直接转成Model
    model_config = ConfigDict(from_attributes=True, extra="forbid")


class ApiResponse(APIModel, Generic[T]):
    """统一响应 envelope：code=0 表示成功；非 0 为错误码（对齐 HTTP 状态码）。"""

    code: int = 0
    message: str = "success"
    data: T | None = None


# 把模型配置（model_config）抽成可复用的基类，按语义分场景继承，
# 避免每个模型重复写配置，同时保证一致的行为边界
class DocumentOut(ORMModel):
    id: str
    filename: str
    content_type: str
    topic: str | None
    effective_date: date | None
    status: str
    error_message: str | None
    chunk_count: int
    index_version: int
    created_at: datetime

    @field_serializer("created_at")
    def _attach_utc(self, value: datetime) -> datetime:
        """MySQL 驱动可能返回无时区的 naive datetime，统一补上 UTC 时区。"""
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


class ChunkOut(ORMModel):
    id: str
    document_id: str
    seq: int
    content: str
    token_count: int


class MilvusChunkOut(APIModel):
    """Milvus 分块（看板展示用）：向量库字段 + 关联文档信息。"""

    id: str
    document_id: str
    seq: int
    content: str
    filename: str | None = None
    topic: str | None = None


class MilvusChunkStats(APIModel):
    """Milvus 分块总览统计。"""

    collection: str
    dimension: int
    total_chunks: int
    indexed_documents: int


class TokenOut(APIModel):
    """登录接口返回的访问令牌。"""

    access_token: str
    token_type: str = "bearer"
