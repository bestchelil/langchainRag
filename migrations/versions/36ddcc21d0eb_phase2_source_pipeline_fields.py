"""phase2_source_pipeline_fields

Revision ID: 36ddcc21d0eb
Revises: c97f7ee38f68
Create Date: 2026-12-10 20:00:12.779148
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '36ddcc21d0eb'
down_revision: Union[str, Sequence[str], None] = 'c97f7ee38f68'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """升级表结构。"""
    # ### 以下命令由 Alembic 自动生成，请按需调整 ###
    op.add_column('knowledge_source', sa.Column('failed_stage', sa.String(length=24), nullable=True))
    op.add_column('knowledge_source', sa.Column('parent_count', sa.Integer(), server_default='0', nullable=False))
    op.add_column('knowledge_source', sa.Column('child_count', sa.Integer(), server_default='0', nullable=False))
    op.add_column('knowledge_source', sa.Column('indexed_chunk_count', sa.Integer(), server_default='0', nullable=False))
    op.add_column('knowledge_source', sa.Column('parser_engine', sa.String(length=32), nullable=True))
    op.add_column('knowledge_source', sa.Column('raw_asset_name', sa.String(length=255), nullable=True))
    # ### Alembic 自动生成命令结束 ###


def downgrade() -> None:
    """降级表结构。"""
    # ### 以下命令由 Alembic 自动生成，请按需调整 ###
    op.drop_column('knowledge_source', 'raw_asset_name')
    op.drop_column('knowledge_source', 'parser_engine')
    op.drop_column('knowledge_source', 'indexed_chunk_count')
    op.drop_column('knowledge_source', 'child_count')
    op.drop_column('knowledge_source', 'parent_count')
    op.drop_column('knowledge_source', 'failed_stage')
    # ### Alembic 自动生成命令结束 ###
