"""ext3c_mcp_and_channels_tables

Revision ID: c7e2f4a9b108
Revises: a4c8d2e1f903
Create Date: 2026-12-17 01:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "c7e2f4a9b108"
down_revision: str | Sequence[str] | None = "a4c8d2e1f903"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "mcp_api_token",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("token_prefix", sa.String(length=24), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=True),
        sa.Column("created_by", sa.String(length=36), nullable=False),
        sa.Column("knowledge_base_ids", sa.JSON(), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default="1", nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_mcp_token_tenant_enabled", "mcp_api_token", ["tenant_id", "enabled"])
    op.create_index(op.f("ix_mcp_api_token_created_by"), "mcp_api_token", ["created_by"])
    op.create_index(op.f("ix_mcp_api_token_tenant_id"), "mcp_api_token", ["tenant_id"])
    op.create_index(
        op.f("ix_mcp_api_token_token_hash"), "mcp_api_token", ["token_hash"], unique=True
    )

    op.create_table(
        "im_channel",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("knowledge_base_id", sa.String(length=36), nullable=False),
        sa.Column("platform", sa.String(length=24), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("config_json", sa.JSON(), nullable=False),
        sa.Column(
            "secrets_encrypted",
            sa.Text().with_variant(mysql.LONGTEXT(), "mysql"),
            nullable=True,
        ),
        sa.Column("enabled", sa.Boolean(), server_default="1", nullable=False),
        sa.Column("last_event_at", sa.DateTime(timezone=True), nullable=True),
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
    op.create_index("ix_im_channel_kb_platform", "im_channel", ["knowledge_base_id", "platform"])
    op.create_index(
        op.f("ix_im_channel_knowledge_base_id"), "im_channel", ["knowledge_base_id"]
    )
    op.create_index(op.f("ix_im_channel_platform"), "im_channel", ["platform"])

    op.create_table(
        "im_channel_session_map",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("channel_id", sa.String(length=36), nullable=False),
        sa.Column("external_chat_id", sa.String(length=128), nullable=False),
        sa.Column("chat_session_id", sa.String(length=36), nullable=False),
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
        sa.ForeignKeyConstraint(["channel_id"], ["im_channel.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("channel_id", "external_chat_id", name="uq_channel_ext_chat"),
    )
    op.create_index(
        op.f("ix_im_channel_session_map_channel_id"), "im_channel_session_map", ["channel_id"]
    )
    op.create_index(
        op.f("ix_im_channel_session_map_chat_session_id"),
        "im_channel_session_map",
        ["chat_session_id"],
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(
        op.f("ix_im_channel_session_map_chat_session_id"), table_name="im_channel_session_map"
    )
    op.drop_index(
        op.f("ix_im_channel_session_map_channel_id"), table_name="im_channel_session_map"
    )
    op.drop_table("im_channel_session_map")

    op.drop_index(op.f("ix_im_channel_platform"), table_name="im_channel")
    op.drop_index(op.f("ix_im_channel_knowledge_base_id"), table_name="im_channel")
    op.drop_index("ix_im_channel_kb_platform", table_name="im_channel")
    op.drop_table("im_channel")

    op.drop_index(op.f("ix_mcp_api_token_token_hash"), table_name="mcp_api_token")
    op.drop_index(op.f("ix_mcp_api_token_tenant_id"), table_name="mcp_api_token")
    op.drop_index(op.f("ix_mcp_api_token_created_by"), table_name="mcp_api_token")
    op.drop_index("ix_mcp_token_tenant_enabled", table_name="mcp_api_token")
    op.drop_table("mcp_api_token")
