"""initial_core_schema

Revision ID: c97f7ee38f68
Revises: 
Create Date: 2026-12-09 21:51:06.640222
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql

revision: str = 'c97f7ee38f68'
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """升级表结构。"""
    # ### 以下命令由 Alembic 自动生成，请按需调整 ###
    op.create_table('audit_log',
    sa.Column('id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), autoincrement=True, nullable=False),
    sa.Column('user_id', sa.String(length=36), nullable=True),
    sa.Column('username', sa.String(length=50), nullable=True),
    sa.Column('action', sa.String(length=50), nullable=False),
    sa.Column('resource_type', sa.String(length=50), nullable=False),
    sa.Column('resource_id', sa.String(length=36), nullable=True),
    sa.Column('detail', sa.Text(), nullable=True),
    sa.Column('ip', sa.String(length=45), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_audit_log_action'), 'audit_log', ['action'], unique=False)
    op.create_index(op.f('ix_audit_log_resource_id'), 'audit_log', ['resource_id'], unique=False)
    op.create_index(op.f('ix_audit_log_user_id'), 'audit_log', ['user_id'], unique=False)
    op.create_table('chat_session',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('tenant_id', sa.String(length=36), nullable=True),
    sa.Column('user_id', sa.String(length=36), nullable=False),
    sa.Column('title', sa.String(length=200), nullable=False),
    sa.Column('knowledge_base_ids', sa.JSON(), nullable=False),
    sa.Column('agent_mode', sa.String(length=24), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_chat_session_tenant_id'), 'chat_session', ['tenant_id'], unique=False)
    op.create_index(op.f('ix_chat_session_user_id'), 'chat_session', ['user_id'], unique=False)
    op.create_table('knowledge_base',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('name', sa.String(length=200), nullable=False),
    sa.Column('created_by', sa.String(length=36), nullable=False),
    sa.Column('tenant_id', sa.String(length=36), nullable=True),
    sa.Column('description', sa.Text(), nullable=True),
    sa.Column('embedding_model_id', sa.String(length=128), server_default='BAAI/bge-m3', nullable=False),
    sa.Column('active_generation', sa.Integer(), server_default='1', nullable=False),
    sa.Column('chunk_config', sa.JSON(), nullable=True),
    sa.Column('retrieval_config', sa.JSON(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_knowledge_base_tenant_id'), 'knowledge_base', ['tenant_id'], unique=False)
    op.create_table('tenant',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('name', sa.String(length=120), nullable=False),
    sa.Column('is_active', sa.Boolean(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('name')
    )
    op.create_table('user',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('username', sa.String(length=50), nullable=False),
    sa.Column('hashed_password', sa.String(length=255), nullable=False),
    sa.Column('role', sa.Enum('admin', 'uploader', 'viewer', name='role'), nullable=False),
    sa.Column('disabled', sa.Boolean(), nullable=False),
    sa.Column('tenant_id', sa.String(length=36), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_user_tenant_id'), 'user', ['tenant_id'], unique=False)
    op.create_index(op.f('ix_user_username'), 'user', ['username'], unique=True)
    op.create_table('chat_message',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('session_id', sa.String(length=36), nullable=False),
    sa.Column('role', sa.String(length=16), nullable=False),
    sa.Column('content', sa.Text().with_variant(mysql.LONGTEXT(), 'mysql'), nullable=False),
    sa.Column('thinking_trace', sa.Text().with_variant(mysql.LONGTEXT(), 'mysql'), nullable=True),
    sa.Column('tool_calls', sa.JSON(), nullable=False),
    sa.Column('citations', sa.JSON(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
    sa.ForeignKeyConstraint(['session_id'], ['chat_session.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_chat_message_session_id'), 'chat_message', ['session_id'], unique=False)
    op.create_table('kg_entity',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('knowledge_base_id', sa.String(length=36), nullable=False),
    sa.Column('name', sa.String(length=200), nullable=False),
    sa.Column('entity_type', sa.String(length=64), nullable=False),
    sa.Column('description', sa.Text(), nullable=True),
    sa.Column('source_chunk_ids', sa.JSON(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
    sa.ForeignKeyConstraint(['knowledge_base_id'], ['knowledge_base.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('knowledge_base_id', 'name', name='uq_kg_entity_kb_name')
    )
    op.create_index(op.f('ix_kg_entity_knowledge_base_id'), 'kg_entity', ['knowledge_base_id'], unique=False)
    op.create_index(op.f('ix_kg_entity_name'), 'kg_entity', ['name'], unique=False)
    op.create_table('knowledge_base_member',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('knowledge_base_id', sa.String(length=36), nullable=False),
    sa.Column('user_id', sa.String(length=36), nullable=False),
    sa.Column('role', sa.Enum('owner', 'editor', 'viewer', name='kbrole'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
    sa.ForeignKeyConstraint(['knowledge_base_id'], ['knowledge_base.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('knowledge_base_id', 'user_id', name='uq_kb_member')
    )
    op.create_index(op.f('ix_knowledge_base_member_knowledge_base_id'), 'knowledge_base_member', ['knowledge_base_id'], unique=False)
    op.create_index(op.f('ix_knowledge_base_member_user_id'), 'knowledge_base_member', ['user_id'], unique=False)
    op.create_table('knowledge_source',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('knowledge_base_id', sa.String(length=36), nullable=False),
    sa.Column('filename', sa.String(length=255), nullable=False),
    sa.Column('source_sha256', sa.String(length=64), nullable=False),
    sa.Column('artifact_path', sa.Text(), nullable=False),
    sa.Column('source_type', sa.String(length=32), server_default='upload', nullable=False),
    sa.Column('connector_id', sa.String(length=36), nullable=True),
    sa.Column('external_id', sa.String(length=255), nullable=True),
    sa.Column('status', sa.String(length=20), server_default='ready', nullable=False),
    sa.Column('error_message', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
    sa.ForeignKeyConstraint(['knowledge_base_id'], ['knowledge_base.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('knowledge_base_id', 'source_sha256', name='uq_kb_source_hash')
    )
    op.create_index(op.f('ix_knowledge_source_connector_id'), 'knowledge_source', ['connector_id'], unique=False)
    op.create_index(op.f('ix_knowledge_source_external_id'), 'knowledge_source', ['external_id'], unique=False)
    op.create_index(op.f('ix_knowledge_source_knowledge_base_id'), 'knowledge_source', ['knowledge_base_id'], unique=False)
    op.create_table('kg_relation',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('knowledge_base_id', sa.String(length=36), nullable=False),
    sa.Column('source_entity_id', sa.String(length=36), nullable=False),
    sa.Column('target_entity_id', sa.String(length=36), nullable=False),
    sa.Column('relation_type', sa.String(length=120), nullable=False),
    sa.Column('weight', sa.Float(), nullable=False),
    sa.Column('source_chunk_id', sa.String(length=36), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
    sa.ForeignKeyConstraint(['knowledge_base_id'], ['knowledge_base.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['source_entity_id'], ['kg_entity.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['target_entity_id'], ['kg_entity.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_kg_relation_knowledge_base_id'), 'kg_relation', ['knowledge_base_id'], unique=False)
    op.create_index(op.f('ix_kg_relation_relation_type'), 'kg_relation', ['relation_type'], unique=False)
    op.create_index(op.f('ix_kg_relation_source_chunk_id'), 'kg_relation', ['source_chunk_id'], unique=False)
    op.create_index(op.f('ix_kg_relation_source_entity_id'), 'kg_relation', ['source_entity_id'], unique=False)
    op.create_index(op.f('ix_kg_relation_target_entity_id'), 'kg_relation', ['target_entity_id'], unique=False)
    op.create_table('knowledge_chunk',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('source_id', sa.String(length=36), nullable=False),
    sa.Column('sequence', sa.Integer(), nullable=False),
    sa.Column('start_offset', sa.Integer(), nullable=False),
    sa.Column('end_offset', sa.Integer(), nullable=False),
    sa.Column('content', sa.Text().with_variant(mysql.LONGTEXT(), 'mysql'), nullable=False),
    sa.Column('locators', sa.JSON(), nullable=False),
    sa.Column('chunk_role', sa.String(length=16), nullable=True),
    sa.Column('parent_id', sa.String(length=36), nullable=True),
    sa.Column('block_type', sa.String(length=20), nullable=True),
    sa.Column('page', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
    sa.ForeignKeyConstraint(['source_id'], ['knowledge_source.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('source_id', 'sequence', name='uq_kb_chunk_sequence')
    )
    op.create_index(op.f('ix_knowledge_chunk_parent_id'), 'knowledge_chunk', ['parent_id'], unique=False)
    op.create_index(op.f('ix_knowledge_chunk_source_id'), 'knowledge_chunk', ['source_id'], unique=False)
    # ### Alembic 自动生成命令结束 ###


def downgrade() -> None:
    """降级表结构。"""
    # ### 以下命令由 Alembic 自动生成，请按需调整 ###
    op.drop_index(op.f('ix_knowledge_chunk_source_id'), table_name='knowledge_chunk')
    op.drop_index(op.f('ix_knowledge_chunk_parent_id'), table_name='knowledge_chunk')
    op.drop_table('knowledge_chunk')
    op.drop_index(op.f('ix_kg_relation_target_entity_id'), table_name='kg_relation')
    op.drop_index(op.f('ix_kg_relation_source_entity_id'), table_name='kg_relation')
    op.drop_index(op.f('ix_kg_relation_source_chunk_id'), table_name='kg_relation')
    op.drop_index(op.f('ix_kg_relation_relation_type'), table_name='kg_relation')
    op.drop_index(op.f('ix_kg_relation_knowledge_base_id'), table_name='kg_relation')
    op.drop_table('kg_relation')
    op.drop_index(op.f('ix_knowledge_source_knowledge_base_id'), table_name='knowledge_source')
    op.drop_index(op.f('ix_knowledge_source_external_id'), table_name='knowledge_source')
    op.drop_index(op.f('ix_knowledge_source_connector_id'), table_name='knowledge_source')
    op.drop_table('knowledge_source')
    op.drop_index(op.f('ix_knowledge_base_member_user_id'), table_name='knowledge_base_member')
    op.drop_index(op.f('ix_knowledge_base_member_knowledge_base_id'), table_name='knowledge_base_member')
    op.drop_table('knowledge_base_member')
    op.drop_index(op.f('ix_kg_entity_name'), table_name='kg_entity')
    op.drop_index(op.f('ix_kg_entity_knowledge_base_id'), table_name='kg_entity')
    op.drop_table('kg_entity')
    op.drop_index(op.f('ix_chat_message_session_id'), table_name='chat_message')
    op.drop_table('chat_message')
    op.drop_index(op.f('ix_user_username'), table_name='user')
    op.drop_index(op.f('ix_user_tenant_id'), table_name='user')
    op.drop_table('user')
    op.drop_table('tenant')
    op.drop_index(op.f('ix_knowledge_base_tenant_id'), table_name='knowledge_base')
    op.drop_table('knowledge_base')
    op.drop_index(op.f('ix_chat_session_user_id'), table_name='chat_session')
    op.drop_index(op.f('ix_chat_session_tenant_id'), table_name='chat_session')
    op.drop_table('chat_session')
    op.drop_index(op.f('ix_audit_log_user_id'), table_name='audit_log')
    op.drop_index(op.f('ix_audit_log_resource_id'), table_name='audit_log')
    op.drop_index(op.f('ix_audit_log_action'), table_name='audit_log')
    op.drop_table('audit_log')
    # ### Alembic 自动生成命令结束 ###
