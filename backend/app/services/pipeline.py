"""入库任务：切分 + 向量化，投递到 Celery 队列异步执行。

- 切分失败（ProcessError）＝文档本身处理不了（空文本/文件缺失）→ 置 failed，不重试。
- 向量化失败（VectorIndexError）＝embedding/Milvus 依赖故障 → 指数退避重试。
- 每次执行独立开 session（worker 进程与 Web 进程的 session 不共享）。
"""

import logging

from celery import shared_task

from backend.app.services.processor import ProcessError, process_document_by_id
from backend.app.services.vector_store import VectorIndexError, index_document_by_id
from backend.db.models import DocumentStatus, PolicyDocument
from backend.db.session import get_session_factory

logger = logging.getLogger(__name__)

MAX_RETRIES = 8  # 依赖故障最多重试 8 次
RETRY_BASE_DELAY = 15  # 秒；指数退避 15 → 30 → 60 → 120 …
RETRY_BACKOFF_MAX = 600  # 单次退避上限 10 分钟


# 定义任务时，不需要导入或依赖某个已经创建的 Celery app 实例
# 当 Celery 应用启动时，它会自动发现并将这些 @shared_task 装饰的函数注册为当前应用的任务。
@shared_task(bind=True, max_retries=MAX_RETRIES)
def ingest_document_task(self, document_id: str) -> str:
    """对单个文档执行入库：切分落库 → 向量化 → ready。"""
    with get_session_factory()() as session:
        # 1) 切分：永久失败，不重试（*_by_id 已置 failed + error_message）
        try:
            process_document_by_id(session, document_id)
        except ProcessError:
            raise
        except Exception as exc:  # DB 抖动等未预期错误：置 failed 兜底，避免静默停在 pending
            _mark_failed(session, document_id, exc)
            raise

        # 2) 向量化：依赖故障重试；重试耗尽或未知错误置 failed
        try:
            index_document_by_id(session, document_id)
        except VectorIndexError as exc:
            if self.request.retries >= self.max_retries:
                raise
            _reset_to_pending(session, document_id)
            # 指数退避：15 → 30 → 60 → 120 … 上限 600s，给暂时挂掉的依赖「喘口气」；
            # 重试安全的前提是切分/向量化都「先删旧再写」的幂等实现（见 processor/vector_store）。
            countdown = min(RETRY_BASE_DELAY * (2**self.request.retries), RETRY_BACKOFF_MAX)
            logger.warning(
                "向量化失败，%ss 后重试（%s/%s）document_id=%s: %s",
                countdown,
                self.request.retries + 1,
                self.max_retries,
                document_id,
                exc,
            )
            raise self.retry(exc=exc, countdown=countdown)
        except Exception as exc:  # DB 抖动等未预期错误：置 failed 兜底，避免静默停在 pending
            _mark_failed(session, document_id, exc)
            raise

    return document_id


def _reset_to_pending(session, document_id: str) -> None:
    """把 index_document_by_id 刚写入的 failed 拨回 pending，供下一次重试。"""
    doc = session.get(PolicyDocument, document_id)
    if doc is not None:
        doc.status = DocumentStatus.pending
        doc.error_message = None
        session.commit()


def _mark_failed(session, document_id: str, exc: Exception) -> None:
    """未预期错误兜底：置 failed + 写 error_message，避免文档无声卡在 pending。"""
    doc = session.get(PolicyDocument, document_id)
    if doc is not None:
        doc.status = DocumentStatus.failed
        doc.error_message = str(exc)[:1000]
        session.commit()
