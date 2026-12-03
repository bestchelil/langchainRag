"""Phase 4 & 5: Add Wiki lifecycle columns and external connector/sync_job tables."""

import sqlalchemy as sa
from alembic import op

revision = "d1e2f3a4b5c6"
down_revision = "c0d1e2f3a4b5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("wiki_page") as batch_op:
        batch_op.add_column(
            sa.Column("status", sa.String(24), nullable=False, server_default="draft")
        )
        batch_op.add_column(sa.Column("published_version", sa.Integer(), nullable=True))
        batch_op.add_column(
            sa.Column("human_edited", sa.Boolean(), nullable=False, server_default="0")
        )

    op.create_table(
        "data_source_connector",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "knowledge_base_id",
            sa.String(36),
            sa.ForeignKey("knowledge_base.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("connector_type", sa.String(32), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("config_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("cron_expr", sa.String(64), nullable=True),
        sa.Column("cursor", sa.String(255), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index(
        "ix_data_source_connector_knowledge_base_id",
        "data_source_connector",
        ["knowledge_base_id"],
    )
    op.create_index(
        "ix_data_source_connector_connector_type",
        "data_source_connector",
        ["connector_type"],
    )

    op.create_table(
        "sync_job",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "connector_id",
            sa.String(36),
            sa.ForeignKey("data_source_connector.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("status", sa.String(24), nullable=False, server_default="running"),
        sa.Column("added_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("updated_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("deleted_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_sync_job_connector_id", "sync_job", ["connector_id"])


def downgrade() -> None:
    op.drop_table("sync_job")
    op.drop_table("data_source_connector")
    with op.batch_alter_table("wiki_page") as batch_op:
        batch_op.drop_column("human_edited")
        batch_op.drop_column("published_version")
        batch_op.drop_column("status")
