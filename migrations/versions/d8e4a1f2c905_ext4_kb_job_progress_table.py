"""ext4_kb_job_progress_table

Revision ID: d8e4a1f2c905
Revises: c7e2f4a9b108
Create Date: 2026-12-21 11:15:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d8e4a1f2c905"
down_revision: str | Sequence[str] | None = "c7e2f4a9b108"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """升级表结构。"""
    op.create_table(
        "kb_job",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("knowledge_base_id", sa.String(length=36), nullable=False),
        sa.Column("source_id", sa.String(length=36), nullable=True),
        sa.Column("job_type", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=24), server_default="queued", nullable=False),
        sa.Column("stage", sa.String(length=32), server_default="queued", nullable=False),
        sa.Column("current", sa.Integer(), server_default="0", nullable=False),
        sa.Column("total", sa.Integer(), server_default="0", nullable=False),
        sa.Column("percent", sa.Integer(), server_default="0", nullable=False),
        sa.Column("message", sa.String(length=500), nullable=True),
        sa.Column("metrics", sa.JSON(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("celery_task_id", sa.String(length=128), nullable=True),
        sa.Column("cancel_requested", sa.Boolean(), server_default="0", nullable=False),
        sa.Column("created_by", sa.String(length=36), nullable=True),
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
        sa.ForeignKeyConstraint(["knowledge_base_id"], ["knowledge_base.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_kb_job_knowledge_base_id"), "kb_job", ["knowledge_base_id"])
    op.create_index(op.f("ix_kb_job_source_id"), "kb_job", ["source_id"])
    op.create_index(op.f("ix_kb_job_job_type"), "kb_job", ["job_type"])
    op.create_index(
        "ix_kb_job_kb_status_updated",
        "kb_job",
        ["knowledge_base_id", "status", "updated_at"],
    )
    op.create_index(
        "ix_kb_job_kb_created",
        "kb_job",
        ["knowledge_base_id", "created_at"],
    )
    op.create_index("ix_kb_job_source_status", "kb_job", ["source_id", "status"])


def downgrade() -> None:
    """降级表结构。"""
    op.drop_index("ix_kb_job_source_status", table_name="kb_job")
    op.drop_index("ix_kb_job_kb_created", table_name="kb_job")
    op.drop_index("ix_kb_job_kb_status_updated", table_name="kb_job")
    op.drop_index(op.f("ix_kb_job_job_type"), table_name="kb_job")
    op.drop_index(op.f("ix_kb_job_source_id"), table_name="kb_job")
    op.drop_index(op.f("ix_kb_job_knowledge_base_id"), table_name="kb_job")
    op.drop_table("kb_job")
