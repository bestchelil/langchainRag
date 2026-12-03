"""GraphRAG ORM models: entities and relations scoped to a knowledge base."""

from sqlalchemy import JSON, Float, ForeignKey, String, Text, UniqueConstraint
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
    source_chunk_id: Mapped[str | None] = mapped_column(String(36), index=True, nullable=True)
