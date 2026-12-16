"""外部数据源连接器（Connector）与增量同步任务 ORM 模型。"""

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
from sqlalchemy.dialects.mysql import LONGTEXT
from sqlalchemy.orm import Mapped, mapped_column

from backend.db.base import Base
from backend.db.models import TimestampMixin, new_id


class DataSourceConnector(TimestampMixin, Base):
    """知识库外部数据源连接器配置（凭据密文与非敏感配置物理分离）。"""

    __tablename__ = "data_source_connector"
    __table_args__ = (
        Index("ix_connector_kb_enabled", "knowledge_base_id", "enabled"),
        Index("ix_connector_kb_type", "knowledge_base_id", "connector_type"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    knowledge_base_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("knowledge_base.id", ondelete="CASCADE"), index=True
    )
    connector_type: Mapped[str] = mapped_column(String(32), index=True)
    name: Mapped[str] = mapped_column(String(120))
    config_json: Mapped[dict] = mapped_column(JSON, default=dict)
    secrets_encrypted: Mapped[str | None] = mapped_column(
        Text().with_variant(LONGTEXT(), "mysql"), nullable=True
    )
    cursor_state: Mapped[dict] = mapped_column(JSON, default=dict)
    cron_expr: Mapped[str | None] = mapped_column(String(64), nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_sync_status: Mapped[str | None] = mapped_column(String(24), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)


class ConnectorSyncJob(TimestampMixin, Base):
    """外部数据源增量同步任务执行历史与游标快照。"""

    __tablename__ = "connector_sync_job"
    __table_args__ = (
        Index("ix_sync_job_kb_conn_created", "knowledge_base_id", "connector_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    knowledge_base_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("knowledge_base.id", ondelete="CASCADE"), index=True
    )
    connector_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("data_source_connector.id", ondelete="CASCADE"), index=True
    )
    trigger_type: Mapped[str] = mapped_column(
        String(24), default="manual", server_default="manual"
    )
    triggered_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    status: Mapped[str] = mapped_column(String(24), default="pending", server_default="pending")
    scanned_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    added_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    updated_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    skipped_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    deleted_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    failed_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    cursor_before: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    cursor_after: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    item_errors: Mapped[list] = mapped_column(JSON, default=list)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
