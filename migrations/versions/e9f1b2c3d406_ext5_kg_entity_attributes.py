"""ext5_kg_entity_attributes

Revision ID: e9f1b2c3d406
Revises: d8e4a1f2c905
Create Date: 2026-12-21 15:35:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e9f1b2c3d406"
down_revision: str | Sequence[str] | None = "d8e4a1f2c905"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """为 kg_entity 新增可空 attributes JSON 列，用于存储 WeKnora 节点属性。"""
    op.add_column("kg_entity", sa.Column("attributes", sa.JSON(), nullable=True))


def downgrade() -> None:
    """移除 kg_entity 的 attributes JSON 列。"""
    op.drop_column("kg_entity", "attributes")
