"""Add WikiFolder table and WeKnora Wiki taxonomy/link/citation metadata columns."""

import sqlalchemy as sa
from alembic import op

revision = "e2f3a4b5c6d7"
down_revision = "d1e2f3a4b5c6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    insp = sa.inspect(op.get_bind())
    if not insp.has_table("wiki_folder"):
        op.create_table(
            "wiki_folder",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column(
                "knowledge_base_id",
                sa.String(36),
                sa.ForeignKey("knowledge_base.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("parent_id", sa.String(36), nullable=True),
            sa.Column("name", sa.String(120), nullable=False),
            sa.Column("slug", sa.String(255), nullable=False),
            sa.Column("depth", sa.Integer(), nullable=False, server_default="1"),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.UniqueConstraint("knowledge_base_id", "slug", name="uq_wiki_folder_kb_slug"),
        )
        op.create_index("ix_wiki_folder_knowledge_base_id", "wiki_folder", ["knowledge_base_id"])
        op.create_index("ix_wiki_folder_parent_id", "wiki_folder", ["parent_id"])

    existing_wp_cols = {c["name"] for c in insp.get_columns("wiki_page")}
    with op.batch_alter_table("wiki_page") as batch_op:
        if "summary" not in existing_wp_cols:
            batch_op.add_column(
                sa.Column("summary", sa.String(1000), nullable=False, server_default="")
            )
        for col_name in (
            "aliases",
            "category_path",
            "in_links",
            "out_links",
            "source_refs",
            "chunk_refs",
        ):
            if col_name not in existing_wp_cols:
                batch_op.add_column(sa.Column(col_name, sa.JSON(), nullable=True))
        if "folder_id" not in existing_wp_cols:
            batch_op.add_column(sa.Column("folder_id", sa.String(36), nullable=True))
            batch_op.create_index("ix_wiki_page_folder_id", ["folder_id"])
        if "wiki_path" not in existing_wp_cols:
            batch_op.add_column(
                sa.Column("wiki_path", sa.String(512), nullable=False, server_default="")
            )
        if "last_edit_source" not in existing_wp_cols:
            batch_op.add_column(
                sa.Column(
                    "last_edit_source", sa.String(24), nullable=False, server_default="pipeline"
                )
            )

    existing_wr_cols = {c["name"] for c in insp.get_columns("wiki_revision")}
    with op.batch_alter_table("wiki_revision") as batch_op:
        if "summary" not in existing_wr_cols:
            batch_op.add_column(
                sa.Column("summary", sa.String(1000), nullable=False, server_default="")
            )
        if "edit_source" not in existing_wr_cols:
            batch_op.add_column(
                sa.Column("edit_source", sa.String(24), nullable=False, server_default="pipeline")
            )


def downgrade() -> None:
    with op.batch_alter_table("wiki_revision") as batch_op:
        batch_op.drop_column("edit_source")
        batch_op.drop_column("summary")

    with op.batch_alter_table("wiki_page") as batch_op:
        batch_op.drop_index("ix_wiki_page_folder_id")
        batch_op.drop_column("last_edit_source")
        batch_op.drop_column("chunk_refs")
        batch_op.drop_column("source_refs")
        batch_op.drop_column("out_links")
        batch_op.drop_column("in_links")
        batch_op.drop_column("wiki_path")
        batch_op.drop_column("category_path")
        batch_op.drop_column("folder_id")
        batch_op.drop_column("aliases")
        batch_op.drop_column("summary")

    op.drop_index("ix_wiki_folder_parent_id", table_name="wiki_folder")
    op.drop_index("ix_wiki_folder_knowledge_base_id", table_name="wiki_folder")
    op.drop_table("wiki_folder")
