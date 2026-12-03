"""Wiki persistence models; importing this module registers additive tables only."""

from sqlalchemy import JSON, Boolean, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.mysql import LONGTEXT
from sqlalchemy.orm import Mapped, mapped_column

from backend.db.base import Base
from backend.db.models import TimestampMixin, new_id


class WikiPage(TimestampMixin, Base):
    __tablename__ = "wiki_page"
    __table_args__ = (UniqueConstraint("knowledge_base_id", "slug", name="uq_wiki_kb_slug"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    knowledge_base_id: Mapped[str] = mapped_column(String(36), index=True)
    slug: Mapped[str] = mapped_column(String(255))
    title: Mapped[str] = mapped_column(String(512))
    page_type: Mapped[str] = mapped_column(String(32))
    content: Mapped[str] = mapped_column(Text().with_variant(LONGTEXT(), "mysql"))
    version: Mapped[int] = mapped_column(Integer, default=1)
    evidence_refs: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(24), default="draft", server_default="draft")
    published_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    human_edited: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")


class WikiRevision(TimestampMixin, Base):
    __tablename__ = "wiki_revision"
    __table_args__ = (UniqueConstraint("page_id", "version", name="uq_wiki_revision"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    page_id: Mapped[str] = mapped_column(String(36), index=True)
    version: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(512))
    page_type: Mapped[str] = mapped_column(String(32))
    content: Mapped[str] = mapped_column(Text().with_variant(LONGTEXT(), "mysql"))
    evidence_refs: Mapped[list] = mapped_column(JSON, default=list)
