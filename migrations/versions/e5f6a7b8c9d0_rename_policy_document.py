"""rename policy_document to technical_document

Revision ID: e5f6a7b8c9d0
Revises: c3d4e5f6a7b8
Create Date: 2026-11-23 20:20:00

政务 → 技术文档 命名级改名：只改表名，字段（topic/effective_date）语义暂保留，
等后续数据库重新设计时一并处理。索引名仍为 ix_policy_document_*（SQLite/MySQL/PG
的 rename_table 均不重命名索引），属纯命名遗留，代码不引用索引名，无功能影响。
"""
import sqlalchemy as sa  # noqa: F401
from alembic import op

revision = "e5f6a7b8c9d0"
down_revision = "c3d4e5f6a7b8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.rename_table("policy_document", "technical_document")


def downgrade() -> None:
    op.rename_table("technical_document", "policy_document")
