"""Wiki persistence models; importing this module registers additive tables only."""

from sqlalchemy import JSON, Boolean, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.mysql import LONGTEXT
from sqlalchemy.orm import Mapped, mapped_column

from backend.db.base import Base
from backend.db.models import TimestampMixin, new_id


class WikiFolder(TimestampMixin, Base):
    """Hierarchical Wiki navigation folder capped at depth 3 (WeKnora parity)."""

    __tablename__ = "wiki_folder"
    __table_args__ = (UniqueConstraint("knowledge_base_id", "slug", name="uq_wiki_folder_kb_slug"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    knowledge_base_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("knowledge_base.id", ondelete="CASCADE"), index=True
    )
    parent_id: Mapped[str | None] = mapped_column(String(36), index=True, nullable=True)
    name: Mapped[str] = mapped_column(String(120))
    slug: Mapped[str] = mapped_column(String(255))
    depth: Mapped[int] = mapped_column(Integer, default=1, server_default="1")


class WikiPage(TimestampMixin, Base):
    __tablename__ = "wiki_page"
    __table_args__ = (UniqueConstraint("knowledge_base_id", "slug", name="uq_wiki_kb_slug"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    knowledge_base_id: Mapped[str] = mapped_column(String(36), index=True)
    slug: Mapped[str] = mapped_column(String(255))
    title: Mapped[str] = mapped_column(String(512))
    page_type: Mapped[str] = mapped_column(String(32))
    summary: Mapped[str] = mapped_column(String(1000), default="", server_default="")
    content: Mapped[str] = mapped_column(Text().with_variant(LONGTEXT(), "mysql"))
    version: Mapped[int] = mapped_column(Integer, default=1)
    evidence_refs: Mapped[list] = mapped_column(JSON, default=list)
    source_refs: Mapped[list] = mapped_column(JSON, default=list)
    chunk_refs: Mapped[list] = mapped_column(JSON, default=list)
    aliases: Mapped[list] = mapped_column(JSON, default=list)
    in_links: Mapped[list] = mapped_column(JSON, default=list)
    out_links: Mapped[list] = mapped_column(JSON, default=list)
    folder_id: Mapped[str | None] = mapped_column(String(36), index=True, nullable=True)
    category_path: Mapped[list] = mapped_column(JSON, default=list)
    wiki_path: Mapped[str] = mapped_column(String(512), default="", server_default="")
    status: Mapped[str] = mapped_column(String(24), default="draft", server_default="draft")
    published_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    human_edited: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    last_edit_source: Mapped[str] = mapped_column(
        String(24), default="pipeline", server_default="pipeline"
    )


class WikiRevision(TimestampMixin, Base):
    __tablename__ = "wiki_revision"
    __table_args__ = (UniqueConstraint("page_id", "version", name="uq_wiki_revision"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    page_id: Mapped[str] = mapped_column(String(36), index=True)
    version: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(512))
    page_type: Mapped[str] = mapped_column(String(32))
    summary: Mapped[str] = mapped_column(String(1000), default="", server_default="")
    content: Mapped[str] = mapped_column(Text().with_variant(LONGTEXT(), "mysql"))
    evidence_refs: Mapped[list] = mapped_column(JSON, default=list)
    edit_source: Mapped[str] = mapped_column(
        String(24), default="pipeline", server_default="pipeline"
    )
