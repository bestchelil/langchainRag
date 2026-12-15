"""Isolated knowledge bases, membership, sources, and chunks."""

import enum

from sqlalchemy import JSON, Enum, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.mysql import LONGTEXT
from sqlalchemy.orm import Mapped, mapped_column

from backend.db.base import Base
from backend.db.models import TimestampMixin, new_id


class KbRole(enum.StrEnum):
    """Knowledge base member role."""

    owner = "owner"
    editor = "editor"
    viewer = "viewer"


class KnowledgeBase(TimestampMixin, Base):
    __tablename__ = "knowledge_base"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(200))
    created_by: Mapped[str] = mapped_column(String(36))
    tenant_id: Mapped[str | None] = mapped_column(String(36), index=True, nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    embedding_model_id: Mapped[str] = mapped_column(
        String(128), default="BAAI/bge-m3", server_default="BAAI/bge-m3"
    )
    active_generation: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    chunk_config: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    retrieval_config: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class KnowledgeBaseMember(TimestampMixin, Base):
    """Per-KB membership and RBAC role."""

    __tablename__ = "knowledge_base_member"
    __table_args__ = (UniqueConstraint("knowledge_base_id", "user_id", name="uq_kb_member"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    knowledge_base_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("knowledge_base.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    role: Mapped[KbRole] = mapped_column(Enum(KbRole), default=KbRole.viewer)


class KnowledgeSource(TimestampMixin, Base):
    """Explicit membership; scoped source document within one knowledge base."""

    __tablename__ = "knowledge_source"
    __table_args__ = (
        UniqueConstraint("knowledge_base_id", "source_sha256", name="uq_kb_source_hash"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    knowledge_base_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("knowledge_base.id", ondelete="RESTRICT"), index=True,
    )
    filename: Mapped[str] = mapped_column(String(255))
    source_sha256: Mapped[str] = mapped_column(String(64))
    artifact_path: Mapped[str] = mapped_column(Text)
    source_type: Mapped[str] = mapped_column(String(32), default="upload", server_default="upload")
    connector_id: Mapped[str | None] = mapped_column(String(36), index=True, nullable=True)
    external_id: Mapped[str | None] = mapped_column(String(255), index=True, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="pending", server_default="pending")
    failed_stage: Mapped[str | None] = mapped_column(String(24), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 图谱抽取状态与向量/文本入库状态解耦（none / pending / building / ready / failed）
    graph_status: Mapped[str] = mapped_column(String(20), default="none", server_default="none")
    graph_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    parent_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    child_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    indexed_chunk_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    parser_engine: Mapped[str | None] = mapped_column(String(32), nullable=True)
    raw_asset_name: Mapped[str | None] = mapped_column(String(255), nullable=True)


class KnowledgeChunk(TimestampMixin, Base):
    """Chunk scoped through its isolated source; never legacy Milvus."""

    __tablename__ = "knowledge_chunk"
    __table_args__ = (UniqueConstraint("source_id", "sequence", name="uq_kb_chunk_sequence"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    source_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("knowledge_source.id", ondelete="RESTRICT"), index=True,
    )
    sequence: Mapped[int] = mapped_column(Integer)
    start_offset: Mapped[int] = mapped_column(Integer)
    end_offset: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(Text().with_variant(LONGTEXT(), "mysql"))
    locators: Mapped[list] = mapped_column(JSON, default=list)
    chunk_role: Mapped[str | None] = mapped_column(String(16), nullable=True)
    parent_id: Mapped[str | None] = mapped_column(String(36), index=True, nullable=True)
    block_type: Mapped[str | None] = mapped_column(String(20), nullable=True)
    page: Mapped[int | None] = mapped_column(Integer, nullable=True)
