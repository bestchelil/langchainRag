"""Auto-Wiki Celery 异步增量同步任务（失败仅记日志，绝不阻塞主入库链路）。"""

from __future__ import annotations

import logging
from typing import Any

from celery import shared_task

from backend.app.config import Settings, get_settings
from backend.app.services.model_factory import create_model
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
    """若已配置 DeepSeek API Key 则构建 LLM 适配器，否则返回 None 走结构化降级生成。"""
    if not str(getattr(settings, "deepseek_api_key", "") or "").strip():
        return None
    model = create_model(temperature=0.2, max_tokens=2000, settings=settings)
    return LangChainLLMProvider(model)


@shared_task(bind=True, max_retries=1)
def sync_kb_wiki_task(
    self: Any,
    knowledge_base_id: str,
    source_id: str | None = None,
    refresh_stale_only: bool = False,
) -> dict[str, Any]:
    """Celery 异步执行指定知识库的 Auto-Wiki 生成/增量刷新任务。"""
    settings = get_settings()
    try:
        with get_session_factory()() as session:
            kb = session.get(KnowledgeBase, knowledge_base_id)
            if kb is None:
                return {"knowledge_base_id": knowledge_base_id, "status": "missing"}
            cfg = get_wiki_config(kb, settings)
            if not cfg["wiki_enabled"]:
                return {"knowledge_base_id": knowledge_base_id, "status": "disabled"}

            llm = build_wiki_llm(settings)
            stats = ingest_kb_wiki(
                session,
                knowledge_base_id=knowledge_base_id,
                llm=llm,
                source_ids=[source_id] if source_id else None,
                granularity=cfg["wiki_granularity"],
                language=cfg["wiki_language"],
                refresh_stale_only=refresh_stale_only,
            )
            session.commit()
            return {"knowledge_base_id": knowledge_base_id, "status": "ok", **stats.to_dict()}
    except WikiBusyError as exc:
        logger.info("Wiki sync skipped because KB=%s is busy: %s", knowledge_base_id, exc)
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
                "Auto-Wiki encountered transient DB deadlock for kb=%s, retrying: %s",
                knowledge_base_id,
                exc,
            )
            raise self.retry(exc=exc, countdown=2) from exc
        logger.warning(
            "Auto-Wiki async sync failed for kb=%s source=%s: %s",
            knowledge_base_id,
            source_id,
            exc,
        )
        return {"knowledge_base_id": knowledge_base_id, "status": "error", "detail": str(exc)}


def enqueue_kb_wiki_sync(
    knowledge_base_id: str,
    *,
    source_id: str | None = None,
    refresh_stale_only: bool = False,
) -> bool:
    """安全投递 Auto-Wiki 异步任务；Broker/Redis 异常仅记告警，绝不抛出阻塞主流程。"""
    try:
        sync_kb_wiki_task.delay(knowledge_base_id, source_id, refresh_stale_only)
        return True
    except Exception as exc:
        logger.warning(
            "Failed to enqueue Auto-Wiki sync task for kb=%s source=%s: %s",
            knowledge_base_id,
            source_id,
            exc,
        )
        return False
