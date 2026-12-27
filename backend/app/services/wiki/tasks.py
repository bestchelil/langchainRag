"""Auto-Wiki Celery 异步增量同步任务（失败仅记日志，绝不阻塞主入库链路）。"""

from __future__ import annotations

import logging
from typing import Any

from celery import shared_task

from backend.app.config import Settings, get_settings
from backend.app.services.jobs import (
    JobCancelledError,
    JobProgressReporter,
    attach_celery_task_id,
    create_kb_job,
    find_active_kb_job,
    is_kb_job_terminal,
)
from backend.app.services.model_factory import (
    build_task_chat_model,
    create_model,
    has_wiki_llm_configured,
)
from backend.app.services.qa.llm_adapter import LangChainLLMProvider
from backend.app.services.wiki.generator import (
    WikiBusyError,
    get_wiki_config,
    ingest_kb_wiki,
)
from backend.db.knowledge_models import KnowledgeBase
from backend.db.session import get_session_factory

logger = logging.getLogger(__name__)


def build_wiki_llm(settings: Settings) -> LangChainLLMProvider | None:
    """若已配置 Wiki 或 DeepSeek API Key 则构建 LLM 适配器，否则返回 None 走结构化降级生成。"""
    if not has_wiki_llm_configured(settings):
        return None
    model = build_task_chat_model(
        settings,
        prefix="wiki",
        create_model_fn=create_model,
    )
    return LangChainLLMProvider(model)


@shared_task(bind=True, max_retries=1)
def sync_kb_wiki_task(
    self: Any,
    knowledge_base_id: str,
    source_id: str | None = None,
    refresh_stale_only: bool = False,
    job_id: str | None = None,
) -> dict[str, Any]:
    """Celery 异步执行指定知识库的 Auto-Wiki 生成/增量刷新任务。"""
    settings = get_settings()
    reporter: JobProgressReporter | None = None
    try:
        with get_session_factory()() as session:
            if job_id and is_kb_job_terminal(session, job_id):
                logger.info(
                    "任务已处于终态，跳过重复投递的 sync_kb_wiki_task job=%s", job_id
                )
                return {
                    "knowledge_base_id": knowledge_base_id,
                    "job_id": job_id,
                    "status": "skipped_terminal",
                }
            kb = session.get(KnowledgeBase, knowledge_base_id)
            if kb is None:
                return {"knowledge_base_id": knowledge_base_id, "status": "missing"}
            cfg = get_wiki_config(kb, settings)
            if not cfg["wiki_enabled"]:
                if job_id:
                    JobProgressReporter(job_id).fail("Auto-Wiki 未启用", message="Auto-Wiki 未启用")
                return {"knowledge_base_id": knowledge_base_id, "status": "disabled"}

            active_job_id = job_id
            if not active_job_id:
                existing = find_active_kb_job(
                    session,
                    knowledge_base_id=knowledge_base_id,
                    job_type="wiki_ingest",
                )
                if existing is not None:
                    active_job_id = existing.id
                else:
                    created = create_kb_job(
                        session,
                        knowledge_base_id=knowledge_base_id,
                        source_id=source_id,
                        job_type="wiki_ingest",
                        stage="queued",
                        message="等待生成 Auto-Wiki 词条…",
                    )
                    session.commit()
                    active_job_id = created.id

            reporter = JobProgressReporter(active_job_id)
            reporter.start(
                stage="wiki_source",
                message="正在准备生成 Auto-Wiki 词条…",
            )

            def _on_progress(payload: dict[str, Any]) -> None:
                reporter.update(
                    stage=str(payload.get("stage") or "wiki_source"),
                    current=int(payload.get("current") or 0),
                    total=int(payload.get("total") or 0),
                    message=str(payload.get("message") or ""),
                    metrics={
                        "created_pages": int(payload.get("created_pages") or 0),
                        "updated_pages": int(payload.get("updated_pages") or 0),
                        "skipped_human_edited": int(payload.get("skipped_human_edited") or 0),
                        "failed_pages": int(payload.get("failed_pages") or 0),
                    },
                    force=bool(payload.get("force", False)),
                )

            llm = build_wiki_llm(settings)
            stats = ingest_kb_wiki(
                session,
                knowledge_base_id=knowledge_base_id,
                llm=llm,
                source_ids=[source_id] if source_id else None,
                granularity=cfg["wiki_granularity"],
                language=cfg["wiki_language"],
                refresh_stale_only=refresh_stale_only,
                concurrency=int(getattr(settings, "wiki_concurrency", 1)),
                commit_per_page=True,
                on_progress=_on_progress,
                check_cancel_fn=reporter.check_cancelled,
            )
            session.commit()
            stats_dict = stats.to_dict()
            has_failed = stats.failed_pages > 0
            skipped_suffix = (
                f"，跳过人工精修 {stats.skipped_human_edited} 页"
                if stats.skipped_human_edited
                else ""
            )
            failed_suffix = f"，失败 {stats.failed_pages} 页" if has_failed else ""
            reporter.complete(
                message=(
                    f"Wiki 生成完成：新增 {stats.created_pages} 页，"
                    f"更新 {stats.updated_pages} 页{skipped_suffix}{failed_suffix}"
                ),
                metrics={
                    "created_pages": stats.created_pages,
                    "updated_pages": stats.updated_pages,
                    "skipped_human_edited": stats.skipped_human_edited,
                    "failed_pages": stats.failed_pages,
                    "linked_pages": stats.linked_pages,
                },
                partial=has_failed,
            )
            return {
                "knowledge_base_id": knowledge_base_id,
                "status": "ok",
                "job_id": active_job_id,
                **stats_dict,
            }
    except JobCancelledError:
        if reporter is not None:
            reporter.cancel(message="Auto-Wiki 生成已安全取消")
        return {"knowledge_base_id": knowledge_base_id, "status": "cancelled", "job_id": job_id}
    except WikiBusyError as exc:
        logger.info("知识库 KB=%s 正忙，跳过本次 Wiki 同步：%s", knowledge_base_id, exc)
        if reporter is not None:
            reporter.cancel(message="已有其他 Wiki 任务正在执行，本次自动跳过")
        return {"knowledge_base_id": knowledge_base_id, "status": "busy"}
    except Exception as exc:
        err_lower = str(exc).lower()
        retries = int(getattr(getattr(self, "request", None), "retries", 0) or 0)
        max_retries = int(getattr(self, "max_retries", 0) or 0)
        if (
            ("deadlock" in err_lower or "1213" in err_lower)
            and retries < max_retries
            and callable(getattr(self, "retry", None))
        ):
            logger.warning(
                "Auto-Wiki 遇到瞬时数据库死锁，准备重试 kb=%s：%s",
                knowledge_base_id,
                exc,
            )
            if reporter is not None:
                reporter.update(
                    stage="wiki_source",
                    message="遇到数据库并发锁冲突，正在重试…",
                    force=True,
                    check_cancel=False,
                )
            raise self.retry(exc=exc, countdown=2) from exc
        logger.warning(
            "Auto-Wiki 异步同步失败 kb=%s source=%s：%s",
            knowledge_base_id,
            source_id,
            exc,
        )
        if reporter is not None:
            reporter.fail(f"{type(exc).__name__}: {exc}", message="Auto-Wiki 生成失败")
        return {"knowledge_base_id": knowledge_base_id, "status": "error", "detail": str(exc)}


def enqueue_kb_wiki_sync(
    knowledge_base_id: str,
    *,
    source_id: str | None = None,
    refresh_stale_only: bool = False,
) -> bool:
    """安全投递 Auto-Wiki 异步任务；Broker/Redis 异常仅记告警，绝不抛出阻塞主流程。"""
    job_id: str | None = None
    try:
        with get_session_factory()() as session:
            active = find_active_kb_job(
                session,
                knowledge_base_id=knowledge_base_id,
                job_type="wiki_ingest",
            )
            if active is not None:
                return True
            job = create_kb_job(
                session,
                knowledge_base_id=knowledge_base_id,
                source_id=source_id,
                job_type="wiki_ingest",
                stage="queued",
                message="已加入 Auto-Wiki 自动同步队列…",
            )
            session.commit()
            job_id = job.id
        task = sync_kb_wiki_task.delay(knowledge_base_id, source_id, refresh_stale_only, job_id)
        if job_id:
            with get_session_factory()() as session:
                attach_celery_task_id(session, job_id, getattr(task, "id", None))
        return True
    except Exception as exc:
        if job_id:
            JobProgressReporter(job_id).fail(str(exc), message="Auto-Wiki 异步入队失败")
        logger.warning(
            "入队 Auto-Wiki 同步任务失败 kb=%s source=%s：%s",
            knowledge_base_id,
            source_id,
            exc,
        )
        return False
