"""GraphRAG ORM models: entities, relations, and indexed chunk-level evidence links."""

from sqlalchemy import JSON, Float, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from backend.db.base import Base
from backend.db.models import TimestampMixin, new_id


class KgEntity(TimestampMixin, Base):
    """Knowledge graph entity node scoped by knowledge_base_id."""

    __tablename__ = "kg_entity"
    __table_args__ = (
        UniqueConstraint("knowledge_base_id", "name", name="uq_kg_entity_kb_name"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    knowledge_base_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("knowledge_base.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(200), index=True)
    entity_type: Mapped[str] = mapped_column(String(64), default="concept")
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 兼容过渡保留字段；Phase 4 起权威证据由 kg_entity_evidence 索引表维护。
    source_chunk_ids: Mapped[list] = mapped_column(JSON, default=list)


class KgRelation(TimestampMixin, Base):
    """Directed relation edge between two KgEntity nodes within a knowledge base."""

    __tablename__ = "kg_relation"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    knowledge_base_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("knowledge_base.id", ondelete="CASCADE"), index=True
    )
    source_entity_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("kg_entity.id", ondelete="CASCADE"), index=True
    )
    target_entity_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("kg_entity.id", ondelete="CASCADE"), index=True
    )
    relation_type: Mapped[str] = mapped_column(String(120), index=True)
    weight: Mapped[float] = mapped_column(Float, default=1.0)
    # 兼容过渡保留字段；Phase 4 起多文档/多切片关系证据由 kg_relation_evidence 维护。
    source_chunk_id: Mapped[str | None] = mapped_column(String(36), index=True, nullable=True)


class KgEntityEvidence(TimestampMixin, Base):
    """实体与来源文档/切片的索引化证据关联表（支持 O(单文档) 精确撤回与溯源）。"""

    __tablename__ = "kg_entity_evidence"
    __table_args__ = (
        UniqueConstraint("entity_id", "chunk_id", name="uq_kg_entity_ev_entity_chunk"),
        Index("ix_kg_entity_ev_kb_source", "knowledge_base_id", "source_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    knowledge_base_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("knowledge_base.id", ondelete="CASCADE"), index=True
    )
    entity_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("kg_entity.id", ondelete="CASCADE"), index=True
    )
    source_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("knowledge_source.id", ondelete="CASCADE"), index=True
    )
    chunk_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("knowledge_chunk.id", ondelete="CASCADE"), index=True
    )


class KgRelationEvidence(TimestampMixin, Base):
    """关系边与来源文档/切片的索引化证据关联表（支持多文档共现累计与单文档零残留撤回）。"""

    __tablename__ = "kg_relation_evidence"
    __table_args__ = (
        UniqueConstraint("relation_id", "chunk_id", name="uq_kg_rel_ev_rel_chunk"),
        Index("ix_kg_rel_ev_kb_source", "knowledge_base_id", "source_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    knowledge_base_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("knowledge_base.id", ondelete="CASCADE"), index=True
    )
    relation_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("kg_relation.id", ondelete="CASCADE"), index=True
    )
    source_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("knowledge_source.id", ondelete="CASCADE"), index=True
    )
    chunk_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("knowledge_chunk.id", ondelete="CASCADE"), index=True
    )
