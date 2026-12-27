"""phase4_graph_evidence_and_status

Revision ID: eb7b23a1319c
Revises: 36ddcc21d0eb
Create Date: 2026-12-11 17:00:31.184681
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'eb7b23a1319c'
down_revision: Union[str, Sequence[str], None] = '36ddcc21d0eb'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """升级表结构。"""
    # ### 以下命令由 Alembic 自动生成，请按需调整 ###
    op.create_table('kg_entity_evidence',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('knowledge_base_id', sa.String(length=36), nullable=False),
    sa.Column('entity_id', sa.String(length=36), nullable=False),
    sa.Column('source_id', sa.String(length=36), nullable=False),
    sa.Column('chunk_id', sa.String(length=36), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
    sa.ForeignKeyConstraint(['chunk_id'], ['knowledge_chunk.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['entity_id'], ['kg_entity.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['knowledge_base_id'], ['knowledge_base.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['source_id'], ['knowledge_source.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('entity_id', 'chunk_id', name='uq_kg_entity_ev_entity_chunk')
    )
    op.create_index('ix_kg_entity_ev_kb_source', 'kg_entity_evidence', ['knowledge_base_id', 'source_id'], unique=False)
    op.create_index(op.f('ix_kg_entity_evidence_chunk_id'), 'kg_entity_evidence', ['chunk_id'], unique=False)
    op.create_index(op.f('ix_kg_entity_evidence_entity_id'), 'kg_entity_evidence', ['entity_id'], unique=False)
    op.create_index(op.f('ix_kg_entity_evidence_knowledge_base_id'), 'kg_entity_evidence', ['knowledge_base_id'], unique=False)
    op.create_index(op.f('ix_kg_entity_evidence_source_id'), 'kg_entity_evidence', ['source_id'], unique=False)
    op.create_table('kg_relation_evidence',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('knowledge_base_id', sa.String(length=36), nullable=False),
    sa.Column('relation_id', sa.String(length=36), nullable=False),
    sa.Column('source_id', sa.String(length=36), nullable=False),
    sa.Column('chunk_id', sa.String(length=36), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
    sa.ForeignKeyConstraint(['chunk_id'], ['knowledge_chunk.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['knowledge_base_id'], ['knowledge_base.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['relation_id'], ['kg_relation.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['source_id'], ['knowledge_source.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('relation_id', 'chunk_id', name='uq_kg_rel_ev_rel_chunk')
    )
    op.create_index('ix_kg_rel_ev_kb_source', 'kg_relation_evidence', ['knowledge_base_id', 'source_id'], unique=False)
    op.create_index(op.f('ix_kg_relation_evidence_chunk_id'), 'kg_relation_evidence', ['chunk_id'], unique=False)
    op.create_index(op.f('ix_kg_relation_evidence_knowledge_base_id'), 'kg_relation_evidence', ['knowledge_base_id'], unique=False)
    op.create_index(op.f('ix_kg_relation_evidence_relation_id'), 'kg_relation_evidence', ['relation_id'], unique=False)
    op.create_index(op.f('ix_kg_relation_evidence_source_id'), 'kg_relation_evidence', ['source_id'], unique=False)
    op.add_column('chat_message', sa.Column('graph_triples', sa.JSON(), nullable=True))
    op.add_column('knowledge_source', sa.Column('graph_status', sa.String(length=20), server_default='none', nullable=False))
    op.add_column('knowledge_source', sa.Column('graph_error', sa.Text(), nullable=True))
    # ### Alembic 自动生成命令结束 ###


def downgrade() -> None:
    """降级表结构。"""
    # ### 以下命令由 Alembic 自动生成，请按需调整 ###
    op.drop_column('knowledge_source', 'graph_error')
    op.drop_column('knowledge_source', 'graph_status')
    op.drop_column('chat_message', 'graph_triples')
    op.drop_index(op.f('ix_kg_relation_evidence_source_id'), table_name='kg_relation_evidence')
    op.drop_index(op.f('ix_kg_relation_evidence_relation_id'), table_name='kg_relation_evidence')
    op.drop_index(op.f('ix_kg_relation_evidence_knowledge_base_id'), table_name='kg_relation_evidence')
    op.drop_index(op.f('ix_kg_relation_evidence_chunk_id'), table_name='kg_relation_evidence')
    op.drop_index('ix_kg_rel_ev_kb_source', table_name='kg_relation_evidence')
    op.drop_table('kg_relation_evidence')
    op.drop_index(op.f('ix_kg_entity_evidence_source_id'), table_name='kg_entity_evidence')
    op.drop_index(op.f('ix_kg_entity_evidence_knowledge_base_id'), table_name='kg_entity_evidence')
    op.drop_index(op.f('ix_kg_entity_evidence_entity_id'), table_name='kg_entity_evidence')
    op.drop_index(op.f('ix_kg_entity_evidence_chunk_id'), table_name='kg_entity_evidence')
    op.drop_index('ix_kg_entity_ev_kb_source', table_name='kg_entity_evidence')
    op.drop_table('kg_entity_evidence')
    # ### Alembic 自动生成命令结束 ###
