"""知识库统一异步任务进度 ORM 模型（文档入库/向量化/图谱/Wiki）。"""

from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.db.base import Base
from backend.db.models import TimestampMixin, new_id

ACTIVE_JOB_STATUSES = frozenset({"queued", "running"})
TERMINAL_JOB_STATUSES = frozenset({"completed", "partial_failed", "failed", "cancelled"})
SINGLETON_KB_JOB_TYPES = frozenset({"graph_rebuild", "wiki_ingest", "vector_reindex"})


class KbJob(TimestampMixin, Base):
    """知识库长耗时异步任务统一进度与审计记录。"""

    __tablename__ = "kb_job"
    __table_args__ = (
        Index("ix_kb_job_kb_status_updated", "knowledge_base_id", "status", "updated_at"),
        Index("ix_kb_job_kb_created", "knowledge_base_id", "created_at"),
        Index("ix_kb_job_source_status", "source_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    knowledge_base_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("knowledge_base.id", ondelete="CASCADE"), index=True
    )
    # 不设硬外键，确保来源文档被删除后历史任务审计记录仍保留可查
    source_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    job_type: Mapped[str] = mapped_column(String(32), index=True)
    status: Mapped[str] = mapped_column(String(24), default="queued", server_default="queued")
    stage: Mapped[str] = mapped_column(String(32), default="queued", server_default="queued")
    current: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    total: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    percent: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    message: Mapped[str | None] = mapped_column(String(500), nullable=True)
    metrics: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    celery_task_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    created_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
