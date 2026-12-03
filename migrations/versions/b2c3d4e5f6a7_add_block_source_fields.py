"""add block source fields to document_chunk

Revision ID: b2c3d4e5f6a7
Revises: a1b2c3d4e5f6
Create Date: 2026-11-16 22:10:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b2c3d4e5f6a7'
down_revision: Union[str, Sequence[str], None] = 'a1b2c3d4e5f6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """只加可空列不回填：存量行 block_type/page/bbox/anchor_id 均为 NULL，
    重处理后由版面感知路径填充；纯文本路径保持 NULL（来源定位「无」）。"""
    op.add_column("document_chunk", sa.Column("block_type", sa.String(length=20), nullable=True))
    op.add_column("document_chunk", sa.Column("page", sa.Integer(), nullable=True))
    op.add_column("document_chunk", sa.Column("bbox", sa.String(length=200), nullable=True))
    op.add_column("document_chunk", sa.Column("anchor_id", sa.String(length=100), nullable=True))


def downgrade() -> None:
    op.drop_column("document_chunk", "anchor_id")
    op.drop_column("document_chunk", "bbox")
    op.drop_column("document_chunk", "page")
    op.drop_column("document_chunk", "block_type")
