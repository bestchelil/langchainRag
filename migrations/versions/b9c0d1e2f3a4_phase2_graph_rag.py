"""Phase 2: Add GraphRAG entity and relation tables."""

import sqlalchemy as sa
from alembic import op

revision = "b9c0d1e2f3a4"
down_revision = "a8b9c0d1e2f3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "kg_entity",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "knowledge_base_id",
            sa.String(36),
            sa.ForeignKey("knowledge_base.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("entity_type", sa.String(64), nullable=False, server_default="concept"),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("source_chunk_ids", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("knowledge_base_id", "name", name="uq_kg_entity_kb_name"),
    )
    op.create_index("ix_kg_entity_knowledge_base_id", "kg_entity", ["knowledge_base_id"])
    op.create_index("ix_kg_entity_name", "kg_entity", ["name"])

    op.create_table(
        "kg_relation",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "knowledge_base_id",
            sa.String(36),
            sa.ForeignKey("knowledge_base.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "source_entity_id",
            sa.String(36),
            sa.ForeignKey("kg_entity.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "target_entity_id",
            sa.String(36),
            sa.ForeignKey("kg_entity.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("relation_type", sa.String(120), nullable=False),
        sa.Column("weight", sa.Float(), nullable=False, server_default="1.0"),
        sa.Column("source_chunk_id", sa.String(36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_kg_relation_knowledge_base_id", "kg_relation", ["knowledge_base_id"])
    op.create_index("ix_kg_relation_source_entity_id", "kg_relation", ["source_entity_id"])
    op.create_index("ix_kg_relation_target_entity_id", "kg_relation", ["target_entity_id"])
    op.create_index("ix_kg_relation_relation_type", "kg_relation", ["relation_type"])
    op.create_index("ix_kg_relation_source_chunk_id", "kg_relation", ["source_chunk_id"])


def downgrade() -> None:
    op.drop_table("kg_relation")
    op.drop_table("kg_entity")
