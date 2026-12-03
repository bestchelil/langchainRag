"""Add Wiki pages and historical evidence snapshots; no existing data changes."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.mysql import LONGTEXT

revision = "d4e5f6a7b8c9"
down_revision = "a7b8c9d0e1f2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for name, identity in (("wiki_page", "knowledge_base_id"), ("wiki_revision", "page_id")):
        columns = [
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column(identity, sa.String(36), nullable=False),
            sa.Column("title", sa.String(512), nullable=False),
            sa.Column("page_type", sa.String(32), nullable=False),
            sa.Column("content", sa.Text().with_variant(LONGTEXT(), "mysql"), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False),
            sa.Column("evidence_refs", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                      nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                      nullable=False),
        ]
        if name == "wiki_page":
            columns += [sa.Column("slug", sa.String(255), nullable=False),
                        sa.UniqueConstraint(identity, "slug", name="uq_wiki_kb_slug")]
        else:
            columns += [sa.UniqueConstraint(identity, "version", name="uq_wiki_revision")]
        op.create_table(name, *columns)
        op.create_index(f"ix_{name}_{identity}", name, [identity])


def downgrade() -> None:
    op.drop_table("wiki_revision")
    op.drop_table("wiki_page")
