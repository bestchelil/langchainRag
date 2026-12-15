"""Auto-Wiki ORM 模型：目录树、维基页面、版本快照与索引化证据关联表。"""

from sqlalchemy import (
    JSON,
    Boolean,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.mysql import LONGTEXT
from sqlalchemy.orm import Mapped, mapped_column

from backend.db.base import Base
from backend.db.models import TimestampMixin, new_id


class WikiFolder(TimestampMixin, Base):
    """知识库内三级以内层级维基导航目录。"""

    __tablename__ = "wiki_folder"
    __table_args__ = (
        UniqueConstraint("knowledge_base_id", "slug", name="uq_wiki_folder_kb_slug"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    knowledge_base_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("knowledge_base.id", ondelete="CASCADE"), index=True
    )
    parent_id: Mapped[str | None] = mapped_column(String(36), index=True, nullable=True)
    name: Mapped[str] = mapped_column(String(120))
    slug: Mapped[str] = mapped_column(String(255))
    depth: Mapped[int] = mapped_column(Integer, default=1, server_default="1")


class WikiPage(TimestampMixin, Base):
    """Auto-Wiki 词条页面主表（支持乐观锁、人工编辑保护与 stale 标脏状态）。"""

    __tablename__ = "wiki_page"
    __table_args__ = (
        UniqueConstraint("knowledge_base_id", "slug", name="uq_wiki_page_kb_slug"),
        Index("ix_wiki_page_kb_status", "knowledge_base_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    knowledge_base_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("knowledge_base.id", ondelete="CASCADE"), index=True
    )
    slug: Mapped[str] = mapped_column(String(255))
    title: Mapped[str] = mapped_column(String(512))
    page_type: Mapped[str] = mapped_column(String(32), default="concept", server_default="concept")
    summary: Mapped[str] = mapped_column(String(1000), default="", server_default="")
    content: Mapped[str] = mapped_column(Text().with_variant(LONGTEXT(), "mysql"))
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    status: Mapped[str] = mapped_column(String(24), default="draft", server_default="draft")
    published_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    human_edited: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    last_edit_source: Mapped[str] = mapped_column(
        String(24), default="pipeline", server_default="pipeline"
    )
    folder_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("wiki_folder.id", ondelete="SET NULL"), index=True, nullable=True
    )
    aliases: Mapped[list] = mapped_column(JSON, default=list)
    in_links: Mapped[list] = mapped_column(JSON, default=list)
    out_links: Mapped[list] = mapped_column(JSON, default=list)
    category_path: Mapped[list] = mapped_column(JSON, default=list)


class WikiPageRevision(TimestampMixin, Base):
    """Wiki 页面不可变历史修订快照，用于版本 Diff 与回滚。"""

    __tablename__ = "wiki_page_revision"
    __table_args__ = (UniqueConstraint("page_id", "version", name="uq_wiki_page_rev"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    knowledge_base_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("knowledge_base.id", ondelete="CASCADE"), index=True
    )
    page_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("wiki_page.id", ondelete="CASCADE"), index=True
    )
    version: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(512))
    page_type: Mapped[str] = mapped_column(String(32), default="concept", server_default="concept")
    summary: Mapped[str] = mapped_column(String(1000), default="", server_default="")
    content: Mapped[str] = mapped_column(Text().with_variant(LONGTEXT(), "mysql"))
    edit_source: Mapped[str] = mapped_column(
        String(24), default="pipeline", server_default="pipeline"
    )


class WikiPageEvidence(TimestampMixin, Base):
    """Wiki 页面与切片/来源/图谱实体的索引化证据关联表（支持 O(单文档) 精确标脏）。"""

    __tablename__ = "wiki_page_evidence"
    __table_args__ = (
        UniqueConstraint("page_id", "chunk_id", name="uq_wiki_ev_page_chunk"),
        Index("ix_wiki_ev_kb_source", "knowledge_base_id", "source_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    knowledge_base_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("knowledge_base.id", ondelete="CASCADE"), index=True
    )
    page_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("wiki_page.id", ondelete="CASCADE"), index=True
    )
    source_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("knowledge_source.id", ondelete="CASCADE"), index=True
    )
    chunk_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("knowledge_chunk.id", ondelete="CASCADE"), index=True
    )
    entity_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("kg_entity.id", ondelete="SET NULL"), index=True, nullable=True
    )
