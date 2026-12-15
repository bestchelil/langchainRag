"""ext2_auto_wiki_tables

Revision ID: f3a1b9c2d4e5
Revises: eb7b23a1319c
Create Date: 2026-12-15 11:30:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "f3a1b9c2d4e5"
down_revision: str | Sequence[str] | None = "eb7b23a1319c"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "wiki_folder",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("knowledge_base_id", sa.String(length=36), nullable=False),
        sa.Column("parent_id", sa.String(length=36), nullable=True),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("slug", sa.String(length=255), nullable=False),
        sa.Column("depth", sa.Integer(), server_default="1", nullable=False),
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
        sa.UniqueConstraint("knowledge_base_id", "slug", name="uq_wiki_folder_kb_slug"),
    )
    op.create_index(
        op.f("ix_wiki_folder_knowledge_base_id"),
        "wiki_folder",
        ["knowledge_base_id"],
        unique=False,
    )
    op.create_index(op.f("ix_wiki_folder_parent_id"), "wiki_folder", ["parent_id"], unique=False)

    op.create_table(
        "wiki_page",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("knowledge_base_id", sa.String(length=36), nullable=False),
        sa.Column("slug", sa.String(length=255), nullable=False),
        sa.Column("title", sa.String(length=512), nullable=False),
        sa.Column("page_type", sa.String(length=32), server_default="concept", nullable=False),
        sa.Column("summary", sa.String(length=1000), server_default="", nullable=False),
        sa.Column(
            "content",
            sa.Text().with_variant(mysql.LONGTEXT(), "mysql"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("status", sa.String(length=24), server_default="draft", nullable=False),
        sa.Column("published_version", sa.Integer(), nullable=True),
        sa.Column("human_edited", sa.Boolean(), server_default="0", nullable=False),
        sa.Column(
            "last_edit_source",
            sa.String(length=24),
            server_default="pipeline",
            nullable=False,
        ),
        sa.Column("folder_id", sa.String(length=36), nullable=True),
        sa.Column("aliases", sa.JSON(), nullable=False),
        sa.Column("in_links", sa.JSON(), nullable=False),
        sa.Column("out_links", sa.JSON(), nullable=False),
        sa.Column("category_path", sa.JSON(), nullable=False),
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
        sa.ForeignKeyConstraint(["folder_id"], ["wiki_folder.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["knowledge_base_id"], ["knowledge_base.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("knowledge_base_id", "slug", name="uq_wiki_page_kb_slug"),
    )
    op.create_index(op.f("ix_wiki_page_folder_id"), "wiki_page", ["folder_id"], unique=False)
    op.create_index(
        "ix_wiki_page_kb_status",
        "wiki_page",
        ["knowledge_base_id", "status"],
        unique=False,
    )
    op.create_index(
        op.f("ix_wiki_page_knowledge_base_id"),
        "wiki_page",
        ["knowledge_base_id"],
        unique=False,
    )

    op.create_table(
        "wiki_page_revision",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("knowledge_base_id", sa.String(length=36), nullable=False),
        sa.Column("page_id", sa.String(length=36), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=512), nullable=False),
        sa.Column("page_type", sa.String(length=32), server_default="concept", nullable=False),
        sa.Column("summary", sa.String(length=1000), server_default="", nullable=False),
        sa.Column(
            "content",
            sa.Text().with_variant(mysql.LONGTEXT(), "mysql"),
            nullable=False,
        ),
        sa.Column("edit_source", sa.String(length=24), server_default="pipeline", nullable=False),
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
        sa.ForeignKeyConstraint(["page_id"], ["wiki_page.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("page_id", "version", name="uq_wiki_page_rev"),
    )
    op.create_index(
        op.f("ix_wiki_page_revision_knowledge_base_id"),
        "wiki_page_revision",
        ["knowledge_base_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_wiki_page_revision_page_id"),
        "wiki_page_revision",
        ["page_id"],
        unique=False,
    )

    op.create_table(
        "wiki_page_evidence",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("knowledge_base_id", sa.String(length=36), nullable=False),
        sa.Column("page_id", sa.String(length=36), nullable=False),
        sa.Column("source_id", sa.String(length=36), nullable=False),
        sa.Column("chunk_id", sa.String(length=36), nullable=False),
        sa.Column("entity_id", sa.String(length=36), nullable=True),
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
        sa.ForeignKeyConstraint(["chunk_id"], ["knowledge_chunk.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["entity_id"], ["kg_entity.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["knowledge_base_id"], ["knowledge_base.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["page_id"], ["wiki_page.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["source_id"], ["knowledge_source.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("page_id", "chunk_id", name="uq_wiki_ev_page_chunk"),
    )
    op.create_index(
        "ix_wiki_ev_kb_source",
        "wiki_page_evidence",
        ["knowledge_base_id", "source_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_wiki_page_evidence_chunk_id"),
        "wiki_page_evidence",
        ["chunk_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_wiki_page_evidence_entity_id"),
        "wiki_page_evidence",
        ["entity_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_wiki_page_evidence_knowledge_base_id"),
        "wiki_page_evidence",
        ["knowledge_base_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_wiki_page_evidence_page_id"),
        "wiki_page_evidence",
        ["page_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_wiki_page_evidence_source_id"),
        "wiki_page_evidence",
        ["source_id"],
        unique=False,
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f("ix_wiki_page_evidence_source_id"), table_name="wiki_page_evidence")
    op.drop_index(op.f("ix_wiki_page_evidence_page_id"), table_name="wiki_page_evidence")
    op.drop_index(
        op.f("ix_wiki_page_evidence_knowledge_base_id"), table_name="wiki_page_evidence"
    )
    op.drop_index(op.f("ix_wiki_page_evidence_entity_id"), table_name="wiki_page_evidence")
    op.drop_index(op.f("ix_wiki_page_evidence_chunk_id"), table_name="wiki_page_evidence")
    op.drop_index("ix_wiki_ev_kb_source", table_name="wiki_page_evidence")
    op.drop_table("wiki_page_evidence")
    op.drop_index(op.f("ix_wiki_page_revision_page_id"), table_name="wiki_page_revision")
    op.drop_index(op.f("ix_wiki_page_revision_knowledge_base_id"), table_name="wiki_page_revision")
    op.drop_table("wiki_page_revision")
    op.drop_index(op.f("ix_wiki_page_knowledge_base_id"), table_name="wiki_page")
    op.drop_index("ix_wiki_page_kb_status", table_name="wiki_page")
    op.drop_index(op.f("ix_wiki_page_folder_id"), table_name="wiki_page")
    op.drop_table("wiki_page")
    op.drop_index(op.f("ix_wiki_folder_parent_id"), table_name="wiki_folder")
    op.drop_index(op.f("ix_wiki_folder_knowledge_base_id"), table_name="wiki_folder")
    op.drop_table("wiki_folder")
