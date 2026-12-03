"""Phase 1: Add tenant, KB membership, generation tracking, and source/chunk fields."""

import sqlalchemy as sa
from alembic import op

revision = "a8b9c0d1e2f3"
down_revision = "f7a8b9c0d1e2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "tenant",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("name", name="uq_tenant_name"),
    )

    op.create_table(
        "knowledge_base_member",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "knowledge_base_id",
            sa.String(36),
            sa.ForeignKey("knowledge_base.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("user_id", sa.String(36), nullable=False),
        sa.Column("role", sa.Enum("owner", "editor", "viewer", name="kbrole"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("knowledge_base_id", "user_id", name="uq_kb_member"),
    )
    op.create_index("ix_kb_member_kb_id", "knowledge_base_member", ["knowledge_base_id"])
    op.create_index("ix_kb_member_user_id", "knowledge_base_member", ["user_id"])

    with op.batch_alter_table("user") as batch_op:
        batch_op.add_column(sa.Column("tenant_id", sa.String(36), nullable=True))
        batch_op.create_index("ix_user_tenant_id", ["tenant_id"])

    with op.batch_alter_table("knowledge_base") as batch_op:
        batch_op.add_column(sa.Column("tenant_id", sa.String(36), nullable=True))
        batch_op.add_column(sa.Column("description", sa.Text(), nullable=True))
        batch_op.add_column(
            sa.Column("embedding_model_id", sa.String(128), nullable=False, server_default="BAAI/bge-m3")
        )
        batch_op.add_column(
            sa.Column("active_generation", sa.Integer(), nullable=False, server_default="1")
        )
        batch_op.add_column(sa.Column("chunk_config", sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column("retrieval_config", sa.JSON(), nullable=True))
        batch_op.create_index("ix_knowledge_base_tenant_id", ["tenant_id"])

    with op.batch_alter_table("knowledge_source") as batch_op:
        batch_op.add_column(
            sa.Column("source_type", sa.String(32), nullable=False, server_default="upload")
        )
        batch_op.add_column(sa.Column("connector_id", sa.String(36), nullable=True))
        batch_op.add_column(sa.Column("external_id", sa.String(255), nullable=True))
        batch_op.add_column(
            sa.Column("status", sa.String(20), nullable=False, server_default="ready")
        )
        batch_op.add_column(sa.Column("error_message", sa.Text(), nullable=True))
        batch_op.create_index("ix_knowledge_source_connector_id", ["connector_id"])
        batch_op.create_index("ix_knowledge_source_external_id", ["external_id"])

    with op.batch_alter_table("knowledge_chunk") as batch_op:
        batch_op.add_column(sa.Column("chunk_role", sa.String(16), nullable=True))
        batch_op.add_column(sa.Column("parent_id", sa.String(36), nullable=True))
        batch_op.add_column(sa.Column("block_type", sa.String(20), nullable=True))
        batch_op.add_column(sa.Column("page", sa.Integer(), nullable=True))
        batch_op.create_index("ix_knowledge_chunk_parent_id", ["parent_id"])


def downgrade() -> None:
    with op.batch_alter_table("knowledge_chunk") as batch_op:
        batch_op.drop_index("ix_knowledge_chunk_parent_id")
        batch_op.drop_column("page")
        batch_op.drop_column("block_type")
        batch_op.drop_column("parent_id")
        batch_op.drop_column("chunk_role")

    with op.batch_alter_table("knowledge_source") as batch_op:
        batch_op.drop_index("ix_knowledge_source_external_id")
        batch_op.drop_index("ix_knowledge_source_connector_id")
        batch_op.drop_column("error_message")
        batch_op.drop_column("status")
        batch_op.drop_column("external_id")
        batch_op.drop_column("connector_id")
        batch_op.drop_column("source_type")

    with op.batch_alter_table("knowledge_base") as batch_op:
        batch_op.drop_index("ix_knowledge_base_tenant_id")
        batch_op.drop_column("retrieval_config")
        batch_op.drop_column("chunk_config")
        batch_op.drop_column("active_generation")
        batch_op.drop_column("embedding_model_id")
        batch_op.drop_column("description")
        batch_op.drop_column("tenant_id")

    with op.batch_alter_table("user") as batch_op:
        batch_op.drop_index("ix_user_tenant_id")
        batch_op.drop_column("tenant_id")

    op.drop_table("knowledge_base_member")
    op.drop_table("tenant")
