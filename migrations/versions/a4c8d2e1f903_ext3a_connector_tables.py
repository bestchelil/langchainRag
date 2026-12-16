"""ext3a_connector_tables

Revision ID: a4c8d2e1f903
Revises: f3a1b9c2d4e5
Create Date: 2026-12-15 16:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "a4c8d2e1f903"
down_revision: str | Sequence[str] | None = "f3a1b9c2d4e5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "data_source_connector",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("knowledge_base_id", sa.String(length=36), nullable=False),
        sa.Column("connector_type", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("config_json", sa.JSON(), nullable=False),
        sa.Column(
            "secrets_encrypted",
            sa.Text().with_variant(mysql.LONGTEXT(), "mysql"),
            nullable=True,
        ),
        sa.Column("cursor_state", sa.JSON(), nullable=False),
        sa.Column("cron_expr", sa.String(length=64), nullable=True),
        sa.Column("enabled", sa.Boolean(), server_default="1", nullable=False),
        sa.Column("last_sync_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_sync_status", sa.String(length=24), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["knowledge_base_id"], ["knowledge_base.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_connector_kb_enabled",
        "data_source_connector",
        ["knowledge_base_id", "enabled"],
        unique=False,
    )
    op.create_index(
        "ix_connector_kb_type",
        "data_source_connector",
        ["knowledge_base_id", "connector_type"],
        unique=False,
    )
    op.create_index(
        op.f("ix_data_source_connector_connector_type"),
        "data_source_connector",
        ["connector_type"],
        unique=False,
    )
    op.create_index(
        op.f("ix_data_source_connector_knowledge_base_id"),
        "data_source_connector",
        ["knowledge_base_id"],
        unique=False,
    )

    op.create_table(
        "connector_sync_job",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("knowledge_base_id", sa.String(length=36), nullable=False),
        sa.Column("connector_id", sa.String(length=36), nullable=False),
        sa.Column("trigger_type", sa.String(length=24), server_default="manual", nullable=False),
        sa.Column("triggered_by", sa.String(length=36), nullable=True),
        sa.Column("status", sa.String(length=24), server_default="pending", nullable=False),
        sa.Column("scanned_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("added_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("updated_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("skipped_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("deleted_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("failed_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("cursor_before", sa.JSON(), nullable=True),
        sa.Column("cursor_after", sa.JSON(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("item_errors", sa.JSON(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["connector_id"], ["data_source_connector.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["knowledge_base_id"], ["knowledge_base.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_sync_job_kb_conn_created",
        "connector_sync_job",
        ["knowledge_base_id", "connector_id", "created_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_connector_sync_job_connector_id"),
        "connector_sync_job",
        ["connector_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_connector_sync_job_knowledge_base_id"),
        "connector_sync_job",
        ["knowledge_base_id"],
        unique=False,
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f("ix_connector_sync_job_knowledge_base_id"), table_name="connector_sync_job")
    op.drop_index(op.f("ix_connector_sync_job_connector_id"), table_name="connector_sync_job")
    op.drop_index("ix_sync_job_kb_conn_created", table_name="connector_sync_job")
    op.drop_table("connector_sync_job")

    op.drop_index(
        op.f("ix_data_source_connector_knowledge_base_id"), table_name="data_source_connector"
    )
    op.drop_index(
        op.f("ix_data_source_connector_connector_type"), table_name="data_source_connector"
    )
    op.drop_index("ix_connector_kb_type", table_name="data_source_connector")
    op.drop_index("ix_connector_kb_enabled", table_name="data_source_connector")
    op.drop_table("data_source_connector")
