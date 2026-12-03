"""preserve canonical structured chunks and multi-page provenance"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision = "f6a7b8c9d0e1"
down_revision = "e5f6a7b8c9d0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("technical_document", sa.Column("structured_bundle_digest", sa.String(64)))
    op.add_column("document_chunk", sa.Column("source_metadata", sa.JSON(none_as_null=True)))
    if op.get_context().dialect.name == "mysql":
        op.alter_column("document_chunk", "content", existing_type=sa.Text(),
                        type_=mysql.LONGTEXT(), existing_nullable=False)


def downgrade() -> None:
    if op.get_context().dialect.name == "mysql":
        # Refuse potential truncation instead of silently damaging canonical blocks.
        if op.get_context().as_sql:
            raise RuntimeError("Structured chunk downgrade requires an online size check")
        oversized = op.get_bind().execute(sa.text(
            "SELECT id FROM document_chunk WHERE OCTET_LENGTH(content) > 65535 LIMIT 1"
        )).scalar()
        if oversized is not None:
            raise RuntimeError("Cannot downgrade: canonical content exceeds MySQL TEXT capacity")
        op.alter_column("document_chunk", "content", existing_type=mysql.LONGTEXT(),
                        type_=sa.Text(), existing_nullable=False)
    op.drop_column("document_chunk", "source_metadata")
    op.drop_column("technical_document", "structured_bundle_digest")
