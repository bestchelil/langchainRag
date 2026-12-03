from datetime import UTC, date, datetime
from typing import Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator

# 定义一个泛型类型变量 T
T = TypeVar("T")


class APIModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ORMModel(APIModel):
    # from_attributes  支持ORM对象直接转成Model
    model_config = ConfigDict(from_attributes=True, extra="forbid")


class ApiResponse(APIModel, Generic[T]):
    """统一响应 envelope：code=0 表示成功；非 0 为错误码（对齐 HTTP 状态码）。"""

    code: int = 0  # 状态码   0 表示成功
    message: str = "success"
    # 泛型数据   接受任意类型数据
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

    @field_serializer("error_message")
    def _safe_error_message(self, value: str | None) -> str | None:
        """历史任务可能保存供应商异常和本机路径；对外只返回安全说明。"""
        return "文档处理失败，请联系管理员检查任务日志后重试" if value else None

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
    block_type: str | None = None
    page: int | None = None
    bbox: str | None = None
    anchor_id: str | None = None
    section_key: str | None = None
    doc_order: int | None = None
    atom_id: str | None = None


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


class UploadCapabilities(APIModel):
    """上传大小按 MiB（1024² 字节）解释；扩展名含前导点。"""

    max_upload_size_mb: int
    max_upload_size_bytes: int
    max_batch_files: int
    allowed_extensions: list[str]
    size_unit: Literal["MiB"] = "MiB"


class TokenOut(APIModel):
    """登录接口返回的访问令牌。"""

    access_token: str
    token_type: str = "bearer"


class AskRequest(APIModel):
    """问答请求体：问题 + 召回数量。"""

    question: str = Field(max_length=2000)
    top_k: int = Field(default=5, ge=1, le=20)

    # 对问题进行预处理：去掉首尾空白；空白问题直接判为非法（422）。
    @field_validator("question")
    @classmethod
    def _strip_and_require_non_empty(cls, value: str) -> str:
        """去掉首尾空白；空白问题直接判为非法（422）。"""
        value = value.strip()
        if not value:
            raise ValueError("问题不能为空")
        return value


class AskSource(APIModel):
    """融合排名后的一个命中子块（展示召回明细）。"""

    document_id: str
    seq: int  # 子块在全文档的连续序号
    parent_seq: int  # 所属父块序号
    content: str
    dense_score: float | None = None  # 向量路余弦相似度
    dense_rank: int | None = None  # 向量路名次
    sparse_score: float | None = None  # BM25 分
    sparse_rank: int | None = None  # BM25 路名次
    rrf_score: float  # 融合分
    rank: int  # 融合名次
    filename: str | None = None
    topic: str | None = None
    block_type: str | None = None  # 来源块类型（版面感知路径有值）
    page: int | None = None  # 来源页码（1-based）
    bbox: str | None = None  # 版面坐标（逗号分隔字符串）
    anchor_id: str | None = None  # 图/表/代码编号锚点
    source_metadata: dict | None = None


class AskContextBlock(APIModel):
    """进入最终上下文的一个父块（可能被预算截断）。"""

    document_id: str
    parent_seq: int
    filename: str | None = None
    topic: str | None = None
    content: str
    truncated: bool = False
    hit_child_seqs: list[int] = []
    block_type: str | None = None  # 来源块类型
    page: int | None = None  # 来源页码（1-based）
    bbox: str | None = None  # 版面坐标（逗号分隔字符串）
    anchor_id: str | None = None  # 图/表/代码编号锚点
    source_metadata: dict | None = None


class AskResponse(APIModel):
    """问答响应：状态说明 + 命中子块明细 + 预算合并后的父块上下文。

    status == "clarification" 时：门控判定检索结果不足以直接作答，answer 为引导语，
    clarifications 是 grounded 候选方向，用户点选后携带其一再次提问。
    """

    answer: str
    status: Literal["generated", "retrieval_only", "clarification"]
    error_code: Literal["GENERATION_FAILED"] | None = None
    clarifications: list[str] = []
    gate_action: str | None = None  # 门控动作：answer | clarify（门控关闭时为 None）
    gate_reason: str | None = None  # 门控判断理由（便于调试）
    sources: list[AskSource]
    context_blocks: list[AskContextBlock]
    context_chars: int
    budget_chars: int


class UploadItemResult(APIModel):
    """批量上传中单个文件的结果（成功 / 内容重复 / 失败）。"""

    filename: str
    status: Literal["success", "duplicate", "failed"]
    document: DocumentOut | None = None
    error: str | None = None


class BatchUploadResponse(APIModel):
    """批量上传响应：逐文件结果 + 汇总计数。"""

    total: int
    succeeded: int
    failed: int
    results: list[UploadItemResult]
