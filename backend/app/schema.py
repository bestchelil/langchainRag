from datetime import date, datetime

from pydantic import BaseModel, ConfigDict


class APIModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ORMModel(APIModel):
    # from_attributes  支持ORM对象直接转成Model
    model_config = ConfigDict(from_attributes=True, extra="forbid")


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
