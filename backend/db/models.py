"""ORM 数据模型：SQLAlchemy 2.x 的 Mapped / mapped_column 声明式写法。

约定：
- TimestampMixin 给所有业务表提供 created_at / updated_at（由数据库生成 UTC 时间）。
- 业务主键 id 一律用 UUID 字符串（new_id），不暴露自增序列，也便于分布式扩展。
"""

import enum
import uuid
from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Enum,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.db.base import Base


def new_id() -> str:
    """生成 UUID 主键字符串。"""
    return str(uuid.uuid4())


class DocumentStatus(str, enum.Enum):
    """文档处理状态。"""

    pending = "pending"  # 已上传，等待切分/入库
    ready = "ready"  # 已切分并完成向量索引
    failed = "failed"  # 处理失败


class Role(str, enum.Enum):
    """用户角色（RBAC）：admin 全权限，uploader 可上传查询，viewer 只读。"""

    admin = "admin"
    uploader = "uploader"
    viewer = "viewer"


class TimestampMixin:
    """混入 created_at / updated_at，统一由数据库服务器生成 UTC 时间。"""

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class PolicyDocument(TimestampMixin, Base):
    """政策文档：上传后进入 pending，切分/向量化完成后置 ready。"""

    __tablename__ = "policy_document"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    filename: Mapped[str] = mapped_column(String(255))
    stored_path: Mapped[str] = mapped_column(String(500))
    content_type: Mapped[str] = mapped_column(String(100))
    topic: Mapped[str | None] = mapped_column(String(100), index=True)
    effective_date: Mapped[date | None] = mapped_column(Date, index=True)
    status: Mapped[DocumentStatus] = mapped_column(
        Enum(DocumentStatus), default=DocumentStatus.pending, index=True
    )
    error_message: Mapped[str | None] = mapped_column(Text)
    chunk_count: Mapped[int] = mapped_column(Integer, default=0)
    index_version: Mapped[int] = mapped_column(Integer, default=1)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    # 新增内容哈希字段，用于去重  避免重复上传文档
    content_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)


class ChunkRole(str, enum.Enum):
    """分块角色：父块（上下文）/ 子块（召回）。存量旧行为 NULL，重处理后即消亡。"""

    parent = "parent"
    child = "child"


class DocumentChunk(TimestampMixin, Base):
    """文档语义分块：每行一个 chunk，供后续向量化 / 检索使用。

    document_id 只建索引、不加外键（与 audit_log 一致），
    删除文档时由业务层显式清理对应 chunks，避免级联复杂度。
    """

    __tablename__ = "document_chunk"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    document_id: Mapped[str] = mapped_column(String(36), index=True)
    seq: Mapped[int] = mapped_column(Integer, index=True)
    content: Mapped[str] = mapped_column(Text)
    token_count: Mapped[int] = mapped_column(Integer, default=0)  # 估算 token 数，仅作元数据
    chunk_role: Mapped[ChunkRole | None] = mapped_column(
        Enum(ChunkRole), nullable=True, comment="父块/子块；NULL=旧单层结构的存量行"
    )
    parent_id: Mapped[str | None] = mapped_column(
        String(36), index=True, nullable=True, comment="子块所属父块的 id（父块自身为 NULL）"
    )


class User(TimestampMixin, Base):
    """系统用户：密码只存 argon2 哈希（hashed_password），绝不存明文。"""

    __tablename__ = "user"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    username: Mapped[str] = mapped_column(String(50), unique=True, index=True)
    hashed_password: Mapped[str] = mapped_column(String(255))
    role: Mapped[Role] = mapped_column(Enum(Role), default=Role.viewer)
    disabled: Mapped[bool] = mapped_column(Boolean, default=False)


class AuditLog(TimestampMixin, Base):
    """审计日志：记录敏感操作（登录/上传/删除）的操作者、对象与来源 IP。

    user_id 只建索引、不加外键，避免删用户时的级联复杂度。
    """

    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(
        # 生产 MySQL 用 BigInteger；SQLite 测试库改用 Integer（SQLite 的 rowid 自增只认 INTEGER）。
        BigInteger().with_variant(Integer, "sqlite"),
        primary_key=True,
        autoincrement=True,
    )
    user_id: Mapped[str | None] = mapped_column(String(36), index=True)
    username: Mapped[str | None] = mapped_column(String(50))
    action: Mapped[str] = mapped_column(String(50), index=True)  # login/upload/delete
    resource_type: Mapped[str] = mapped_column(String(50))
    resource_id: Mapped[str | None] = mapped_column(String(36), index=True)
    detail: Mapped[str | None] = mapped_column(Text)
    ip: Mapped[str | None] = mapped_column(String(45))
