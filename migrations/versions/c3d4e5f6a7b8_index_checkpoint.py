"""Persist resumable indexing checkpoints; existing ready documents stay unchanged.

Revision ID: c3d4e5f6a7b8
Revises: b2c3d4e5f6a7
"""

import sqlalchemy as sa
from alembic import op

revision = "c3d4e5f6a7b8"
down_revision = "b2c3d4e5f6a7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "policy_document", sa.Column("processing_fingerprint", sa.String(64), nullable=True)
    )
    op.add_column(
        "policy_document",
        sa.Column("indexed_chunk_count", sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    op.drop_column("policy_document", "indexed_chunk_count")
    op.drop_column("policy_document", "processing_fingerprint")
