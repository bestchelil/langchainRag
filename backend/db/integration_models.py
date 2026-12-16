"""Extension-3C 外部协议与消息渠道 ORM 模型：MCP Token 与 IM Channels。"""

from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.mysql import LONGTEXT
from sqlalchemy.orm import Mapped, mapped_column

from backend.db.base import Base
from backend.db.models import TimestampMixin, new_id


class McpApiToken(TimestampMixin, Base):
    """MCP Server 独立只读 API Token（仅存储 SHA-256 哈希）。"""

    __tablename__ = "mcp_api_token"
    __table_args__ = (
        Index("ix_mcp_token_tenant_enabled", "tenant_id", "enabled"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(120))
    token_prefix: Mapped[str] = mapped_column(String(24))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    tenant_id: Mapped[str | None] = mapped_column(String(36), index=True, nullable=True)
    created_by: Mapped[str] = mapped_column(String(36), index=True)
    knowledge_base_ids: Mapped[list] = mapped_column(JSON, default=list)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ImChannel(TimestampMixin, Base):
    """IM 消息渠道配置（飞书 / 企业微信 / 钉钉）。"""

    __tablename__ = "im_channel"
    __table_args__ = (
        Index("ix_im_channel_kb_platform", "knowledge_base_id", "platform"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    knowledge_base_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("knowledge_base.id", ondelete="CASCADE"), index=True
    )
    platform: Mapped[str] = mapped_column(String(24), index=True)
    name: Mapped[str] = mapped_column(String(120))
    config_json: Mapped[dict] = mapped_column(JSON, default=dict)
    secrets_encrypted: Mapped[str | None] = mapped_column(
        Text().with_variant(LONGTEXT(), "mysql"), nullable=True
    )
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    last_event_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ImChannelSessionMap(TimestampMixin, Base):
    """外部 IM 会话到内部受控 ChatSession(agent_mode='rag') 的映射。"""

    __tablename__ = "im_channel_session_map"
    __table_args__ = (
        UniqueConstraint("channel_id", "external_chat_id", name="uq_channel_ext_chat"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    channel_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("im_channel.id", ondelete="CASCADE"), index=True
    )
    external_chat_id: Mapped[str] = mapped_column(String(128))
    chat_session_id: Mapped[str] = mapped_column(String(36), index=True)
