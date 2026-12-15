"""Chat session and message ORM models for ReAct Agent conversations."""

from sqlalchemy import JSON, ForeignKey, String, Text
from sqlalchemy.dialects.mysql import LONGTEXT
from sqlalchemy.orm import Mapped, mapped_column

from backend.db.base import Base
from backend.db.models import TimestampMixin, new_id


class ChatSession(TimestampMixin, Base):
    """Multi-turn conversation session bound to user, tenant, and target KBs."""

    __tablename__ = "chat_session"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str | None] = mapped_column(String(36), index=True, nullable=True)
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    title: Mapped[str] = mapped_column(String(200), default="新对话")
    knowledge_base_ids: Mapped[list] = mapped_column(JSON, default=list)
    agent_mode: Mapped[str] = mapped_column(String(24), default="react")  # react | rag


class ChatMessage(TimestampMixin, Base):
    """Single message within a ChatSession, preserving thinking trace and citations."""

    __tablename__ = "chat_message"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    session_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("chat_session.id", ondelete="CASCADE"), index=True
    )
    role: Mapped[str] = mapped_column(String(16))  # user | assistant | system
    content: Mapped[str] = mapped_column(Text().with_variant(LONGTEXT(), "mysql"))
    thinking_trace: Mapped[str | None] = mapped_column(
        Text().with_variant(LONGTEXT(), "mysql"), nullable=True
    )
    tool_calls: Mapped[list] = mapped_column(JSON, default=list)
    citations: Mapped[list] = mapped_column(JSON, default=list)
    # Phase 4 GraphRAG 双溯源：保存本条回答参考的知识图谱三元组列表
    graph_triples: Mapped[list | None] = mapped_column(JSON, nullable=True)
