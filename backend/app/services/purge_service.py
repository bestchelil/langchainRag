"""Fail-closed physical removal of already-soft-deleted documents."""

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from backend.app.config import get_settings
from backend.app.services import vector_store
from backend.db.models import AuditLog, DocumentChunk, TechnicalDocument, User

logger = logging.getLogger(__name__)
DEFAULT_RETAIN_DAYS = 7


class PurgeError(RuntimeError):
    """A purge stopped; preceding documents may already have committed."""

    def __init__(self, document_id: str, deleted_count: int, stage: str):
        self.document_id = document_id
        self.deleted_count = deleted_count
        self.stage = stage
        super().__init__(f"清扫失败 document_id={document_id} stage={stage} 已清除={deleted_count}")


def deleted_documents_query(*, retain_days: int | None = DEFAULT_RETAIN_DAYS):
    """没有选择每块墓碑；非负天数适用于保留。"""
    if retain_days is not None and retain_days < 0:
        raise ValueError("retain_days 必须为非负数或 None")
    query = select(TechnicalDocument.id).where(TechnicalDocument.deleted_at.is_not(None))
    if retain_days is not None:
        cutoff = datetime.now(UTC) - timedelta(days=retain_days)
        query = query.where(TechnicalDocument.deleted_at < cutoff)
    return query.order_by(TechnicalDocument.deleted_at, TechnicalDocument.id)


def purge_deleted_documents(
    session: Session,
    *,
    retain_days: int | None = DEFAULT_RETAIN_DAYS,
    actor: User | None = None,
    ip: str | None = None,
) -> int:
    """清除符合条件的墓碑，每个文档独立提交。

    milvus 必须在文件/数据库删除之前确认删除。
    删除失败会保留墓碑以便稍后进行对账/重试；已经提交的行保持完成状态。
    显式传递 retain_days=None 会清除 *所有* 软删除的文档。

    :param
    session: 数据库会话
    """

    # 执行一条“查询待清理文档 ID”的 SELECT，并把结果转成一个纯 Python 的 id 列表
    document_ids = list(session.scalars(deleted_documents_query(retain_days=retain_days)).all())
    removed = 0

    for document_id in document_ids:
        try:
            # 锁定并重新检查资格，以确保同时进行的恢复不会被清除。

            """
            with_for_update() 是 SQLAlchemy 用来实现 数据库行级悲观锁 的核心方法。
            在你给出的代码中，它的作用是：
            在事务提交或回滚之前，独占性地“冻结”住那一条符合条件的 TechnicalDocument 记录，防止其他并发事务修改或删除它。
            """  # noqa: E501
            doc = session.scalar(
                select(TechnicalDocument)
                .where(TechnicalDocument.id == document_id, TechnicalDocument.deleted_at.is_not(None))
                .with_for_update()  # 行锁
            )
            # doc  接收的是：在行锁保护下、从数据库加载（或从 identity map 取出）的那一条 TechnicalDocument ORM 实例  # noqa: E501
            # TechnicalDocument 示例对象
            if doc is None:
                session.rollback()
                continue
            deleted_at = doc.deleted_at
            if deleted_at is None:
                session.rollback()
                continue

            """
            tzinfo 是 Python datetime 对象上的一个属性，表示这个时间属于哪个时区。
            它的类型是 datetime.tzinfo 抽象基类的实例（比如 timezone.utc、ZoneInfo("Asia/Shanghai")），或者 None

            这里做的就是一个简单的时区转换
            边界情况：如果 deleted_at 是 None，那么 tzinfo 也会是 None
            """  # noqa: E501
            if deleted_at.tzinfo is None:
                deleted_at = deleted_at.replace(tzinfo=UTC)
            if retain_days is not None and deleted_at >= (
                datetime.now(UTC) - timedelta(days=retain_days)
            ):
                session.rollback()
                continue
            settings = get_settings()
            try:
                client = vector_store.get_milvus_client(settings.milvus_uri)
                # 一个缺失的集合没有向量；连接/查询错误必须
                # 传播，以便墓碑保留以供以后对账。
                # 传入的是 Milvus 的「Collection 名称」
                if client.has_collection(settings.milvus_collection):
                    # 根据文档 ID 删除向量   传入的参数：Milvus 客户端、Milvus 集合名称（collection）、文档 ID  # noqa: E501
                    vector_store.delete_document_vectors(
                        client, settings.milvus_collection, document_id
                    )
            except Exception as exc:
                raise PurgeError(document_id, removed, "milvus") from exc
            try:
                # 缺失的文件是正常的（软删除通常已经删除了它们）。
                Path(doc.stored_path).unlink(missing_ok=True)
            except OSError as exc:
                raise PurgeError(document_id, removed, "file") from exc
            session.execute(delete(DocumentChunk).where(DocumentChunk.document_id == document_id))
            session.delete(doc)
            # 添加审计日志
            session.add(
                AuditLog(
                    user_id=actor.id if actor else None,
                    username=actor.username if actor else "system",
                    action="purge_deleted",
                    resource_type="technical_document",
                    resource_id=document_id,
                    detail=doc.filename,
                    ip=ip,
                )
            )
            session.commit()
            removed += 1
            logger.info(
                "已物理清除软删文档 document_id=%s actor=%s",
                document_id,
                actor.username if actor else "system",
            )
        except Exception:
            session.rollback()
            logger.exception("物理清扫中断 document_id=%s 已清除=%s", document_id, removed)
            raise
    return removed
