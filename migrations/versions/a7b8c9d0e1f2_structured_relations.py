"""Add lookup indexes for the structured PDF document graph."""

import sqlalchemy as sa
from alembic import op

revision = "a7b8c9d0e1f2"
down_revision = "f6a7b8c9d0e1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("document_chunk", sa.Column("section_key", sa.String(200)))
    op.add_column("document_chunk", sa.Column("doc_order", sa.Integer()))
    op.add_column("document_chunk", sa.Column("atom_id", sa.String(100)))
    op.create_index("ix_chunk_doc_section_order", "document_chunk",
                    ["document_id", "section_key", "doc_order"])
    op.create_index("ix_chunk_doc_atom", "document_chunk", ["document_id", "atom_id"])


def downgrade() -> None:
    op.drop_index("ix_chunk_doc_atom", table_name="document_chunk")
    op.drop_index("ix_chunk_doc_section_order", table_name="document_chunk")
    op.drop_column("document_chunk", "atom_id")
    op.drop_column("document_chunk", "doc_order")
    op.drop_column("document_chunk", "section_key")
