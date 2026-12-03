"""parent_child_chunks

Revision ID: a1b2c3d4e5f6
Revises: 303bbc682d9b
Create Date: 2026-11-09 21:35:57.253727

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a1b2c3d4e5f6'
down_revision: Union[str, Sequence[str], None] = '303bbc682d9b'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """只加列不回填：存量行 chunk_role=NULL 表示旧单层结构，全量重处理（Phase 8）后消亡。"""
    op.add_column(
        "document_chunk",
        sa.Column("chunk_role", sa.Enum("parent", "child", name="chunkrole"), nullable=True),
    )
    op.add_column("document_chunk", sa.Column("parent_id", sa.String(length=36), nullable=True))
    op.create_index(op.f("ix_document_chunk_parent_id"), "document_chunk", ["parent_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_document_chunk_parent_id"), table_name="document_chunk")
    op.drop_column("document_chunk", "parent_id")
    op.drop_column("document_chunk", "chunk_role")
    # MySQL 的 ENUM 类型随列删除自动清理；SQLite 测试库同理。
