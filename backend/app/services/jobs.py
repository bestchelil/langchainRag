"""知识库统一异步任务进度服务：独立短事务写入、节流、ETA 计算与安全取消。"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.db.job_models import (
    ACTIVE_JOB_STATUSES,
    TERMINAL_JOB_STATUSES,
    KbJob,
)
from backend.db.session import get_session_factory

logger = logging.getLogger(__name__)


class JobCancelledError(RuntimeError):
    """任务收到安全取消请求，在批次/切片/页面边界提前退出。"""


def _now_utc() -> datetime:
    return datetime.now(UTC)


def _clamp_percent(value: int | float) -> int:
    return max(0, min(100, int(round(value))))


def create_kb_job(
    session: Session,
    *,
    knowledge_base_id: str,
    job_type: str,
    source_id: str | None = None,
    stage: str = "queued",
    message: str | None = None,
    metrics: dict[str, Any] | None = None,
    created_by: str | None = None,
    total: int = 0,
) -> KbJob:
    """在当前业务会话中创建一条排队中的 KbJob（由调用方决定 flush/commit）。"""
    job = KbJob(
        knowledge_base_id=knowledge_base_id,
        source_id=source_id,
        job_type=job_type,
        status="queued",
        stage=stage,
        current=0,
        total=max(0, int(total)),
        percent=0,
        message=(message or "")[:500] or None,
        metrics=dict(metrics) if metrics else None,
        created_by=created_by,
        cancel_requested=False,
    )
    session.add(job)
    session.flush()
    return job


def find_active_kb_job(
    session: Session,
    *,
    knowledge_base_id: str,
    job_type: str,
    source_id: str | None = None,
) -> KbJob | None:
    """查找同知识库、同类型（及可选 source_id）正在排队或执行中的任务以实现幂等复用。"""
    stmt = (
        select(KbJob)
        .where(
            KbJob.knowledge_base_id == knowledge_base_id,
            KbJob.job_type == job_type,
            KbJob.status.in_(tuple(ACTIVE_JOB_STATUSES)),
        )
        .order_by(KbJob.created_at.desc())
        .limit(1)
    )
    if source_id is not None:
        stmt = stmt.where(KbJob.source_id == source_id)
    return session.scalar(stmt)


def is_kb_job_terminal(session: Session, job_id: str | None) -> bool:
    """检查指定 KbJob 是否已进入终态（用于 Celery 长任务重投幂等防重）。"""
    if not job_id:
        return False
    status = session.scalar(select(KbJob.status).where(KbJob.id == job_id))
    return bool(status in TERMINAL_JOB_STATUSES)


def get_kb_job(
    session: Session,
    *,
    knowledge_base_id: str,
    job_id: str,
) -> KbJob | None:
    return session.scalar(
        select(KbJob).where(
            KbJob.id == job_id,
            KbJob.knowledge_base_id == knowledge_base_id,
        )
    )


def list_kb_jobs(
    session: Session,
    *,
    knowledge_base_id: str,
    active_only: bool = False,
    job_type: str | None = None,
    limit: int = 20,
) -> list[KbJob]:
    stmt = select(KbJob).where(KbJob.knowledge_base_id == knowledge_base_id)
    if active_only:
        stmt = stmt.where(KbJob.status.in_(tuple(ACTIVE_JOB_STATUSES)))
    if job_type:
        stmt = stmt.where(KbJob.job_type == job_type)
    stmt = stmt.order_by(KbJob.created_at.desc(), KbJob.id.desc()).limit(
        max(1, min(100, int(limit)))
    )
    return list(session.scalars(stmt).all())


def attach_celery_task_id(session: Session, job_id: str, task_id: str | None) -> None:
    if not task_id:
        return
    job = session.get(KbJob, job_id)
    if job is not None:
        job.celery_task_id = str(task_id)[:128]
        session.commit()


def request_cancel_kb_job(
    session: Session,
    *,
    knowledge_base_id: str,
    job_id: str,
) -> KbJob | None:
    """请求取消任务：queued 态直接收敛为 cancelled；running 态置标志位待 Worker 安全退出。"""
    job = get_kb_job(session, knowledge_base_id=knowledge_base_id, job_id=job_id)
    if job is None:
        return None
    if job.status in TERMINAL_JOB_STATUSES:
        return job
    job.cancel_requested = True
    if job.status == "queued":
        job.status = "cancelled"
        job.stage = "cancelled"
        job.message = "任务已在排队阶段取消"
        job.finished_at = _now_utc()
    else:
        job.message = f"{job.message or '任务执行中'}（正在安全取消…）"[:500]
    session.flush()
    return job


def serialize_kb_job(job: KbJob) -> dict[str, Any]:
    return {
        "id": job.id,
        "knowledge_base_id": job.knowledge_base_id,
        "source_id": job.source_id,
        "job_type": job.job_type,
        "status": job.status,
        "stage": job.stage,
        "current": int(job.current or 0),
        "total": int(job.total or 0),
        "percent": int(job.percent or 0),
        "message": job.message,
        "metrics": dict(job.metrics or {}),
        "error_message": job.error_message,
        "celery_task_id": job.celery_task_id,
        "cancel_requested": bool(job.cancel_requested),
        "created_by": job.created_by,
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "updated_at": job.updated_at.isoformat() if job.updated_at else None,
    }


def compute_eta_sec(elapsed_sec: float, current: int, total: int) -> int | None:
    if total <= 0 or current <= 0 or current >= total or elapsed_sec <= 0:
        return None
    rate = elapsed_sec / current
    return max(1, int(round(rate * (total - current))))


class JobProgressReporter:
    """线程安全的独立短事务进度报告器：节流写库、计算 ETA、检测取消标志且不破坏业务事务。"""

    def __init__(
        self,
        job_id: str,
        *,
        session_factory: Callable[[], Session] | None = None,
        min_interval_sec: float = 1.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.job_id = job_id
        self._session_factory = session_factory
        self._min_interval_sec = max(0.0, float(min_interval_sec))
        self._clock = clock
        self._lock = threading.Lock()
        self._started_monotonic = clock()
        self._last_write_monotonic = 0.0
        self._last_stage: str | None = None
        self._cancel_cached = False

    def _elapsed_sec(self) -> float:
        return round(max(0.0, self._clock() - self._started_monotonic), 1)

    def _write(
        self,
        *,
        status: str | None = None,
        stage: str | None = None,
        current: int | None = None,
        total: int | None = None,
        percent: int | float | None = None,
        message: str | None = None,
        metrics: dict[str, Any] | None = None,
        error_message: str | None = None,
        force: bool = False,
        eta_current: int | None = None,
        eta_total: int | None = None,
    ) -> bool:
        with self._lock:
            now = self._clock()
            stage_changed = stage is not None and stage != self._last_stage
            is_terminal = status in TERMINAL_JOB_STATUSES if status is not None else False
            reached_end = (
                current is not None
                and total is not None
                and total > 0
                and current >= total
            )
            if (
                not force
                and not stage_changed
                and not is_terminal
                and status is None
                and not reached_end
                and self._last_write_monotonic > 0.0
                and (now - self._last_write_monotonic) < self._min_interval_sec
            ):
                return self._cancel_cached

            factory = self._session_factory or get_session_factory()
            try:
                with factory() as prog_session:
                    job = prog_session.get(KbJob, self.job_id)
                    if job is None:
                        return False

                    if job.status in TERMINAL_JOB_STATUSES and not is_terminal:
                        self._cancel_cached = bool(job.cancel_requested)
                        return self._cancel_cached

                    now_dt = _now_utc()
                    if status is not None:
                        job.status = status
                        if status == "running" and job.started_at is None:
                            job.started_at = now_dt
                        if status in TERMINAL_JOB_STATUSES:
                            job.finished_at = now_dt
                    if stage is not None:
                        job.stage = stage[:32]
                    if current is not None:
                        job.current = max(0, int(current))
                    if total is not None:
                        job.total = max(0, int(total))

                    if status == "completed" or status == "partial_failed":
                        if final_cur := (current if current is not None else job.total):
                            job.current = max(job.current, int(final_cur))
                    if percent is not None:
                        job.percent = _clamp_percent(percent)
                    elif job.total > 0:
                        job.percent = _clamp_percent((job.current / job.total) * 100.0)

                    if message is not None:
                        job.message = message[:500] if message else None
                    if error_message is not None:
                        job.error_message = error_message[:1000] if error_message else None

                    merged_metrics = dict(job.metrics or {})
                    if metrics:
                        merged_metrics.update(metrics)
                    elapsed = self._elapsed_sec()
                    merged_metrics["elapsed_sec"] = elapsed
                    if is_terminal:
                        merged_metrics.pop("eta_sec", None)
                    else:
                        e_cur = eta_current if eta_current is not None else job.current
                        e_tot = eta_total if eta_total is not None else job.total
                        eta = compute_eta_sec(elapsed, e_cur, e_tot)
                        if eta is not None:
                            merged_metrics["eta_sec"] = eta
                        else:
                            merged_metrics.pop("eta_sec", None)
                    job.metrics = merged_metrics

                    cancelled = bool(job.cancel_requested)
                    prog_session.commit()

                    self._last_write_monotonic = now
                    if stage is not None:
                        self._last_stage = stage
                    self._cancel_cached = cancelled
                    return cancelled
            except Exception as exc:
                logger.warning("更新任务进度失败 kb_job=%s：%s", self.job_id, exc)
                return self._cancel_cached

    def start(
        self,
        *,
        stage: str = "running",
        message: str | None = None,
        total: int = 0,
        metrics: dict[str, Any] | None = None,
    ) -> None:
        with self._lock:
            self._started_monotonic = self._clock()
        cancelled = self._write(
            status="running",
            stage=stage,
            current=0,
            total=total,
            percent=0,
            message=message,
            metrics=metrics,
            force=True,
        )
        if cancelled:
            raise JobCancelledError("任务在启动前已被取消")

    def reset_timer(self) -> None:
        """在获取互斥锁等阻塞阶段结束后重置计时起点，避免等锁耗时污染 elapsed_sec / ETA。"""
        with self._lock:
            self._started_monotonic = self._clock()
            self._last_write_monotonic = 0.0

    def update(
        self,
        *,
        stage: str | None = None,
        current: int | None = None,
        total: int | None = None,
        percent: int | float | None = None,
        message: str | None = None,
        metrics: dict[str, Any] | None = None,
        force: bool = False,
        check_cancel: bool = True,
        eta_current: int | None = None,
        eta_total: int | None = None,
    ) -> None:
        cancelled = self._write(
            stage=stage,
            current=current,
            total=total,
            percent=percent,
            message=message,
            metrics=metrics,
            force=force,
            eta_current=eta_current,
            eta_total=eta_total,
        )
        if check_cancel and cancelled:
            raise JobCancelledError("任务收到取消请求")

    def check_cancelled(self, *, force: bool = False) -> None:
        with self._lock:
            if self._cancel_cached:
                raise JobCancelledError("任务收到取消请求")
            now = self._clock()
            if (
                not force
                and self._last_write_monotonic > 0.0
                and (now - self._last_write_monotonic) < self._min_interval_sec
            ):
                return
        factory = self._session_factory or get_session_factory()
        try:
            with factory() as prog_session:
                val = prog_session.scalar(
                    select(KbJob.cancel_requested).where(KbJob.id == self.job_id)
                )
                if val:
                    with self._lock:
                        self._cancel_cached = True
                    raise JobCancelledError("任务收到取消请求")
        except JobCancelledError:
            raise
        except Exception as exc:
            logger.warning("检查任务取消标记失败 kb_job=%s：%s", self.job_id, exc)

    def complete(
        self,
        *,
        message: str | None = None,
        metrics: dict[str, Any] | None = None,
        partial: bool = False,
        total: int | None = None,
    ) -> None:
        final_total = max(0, int(total)) if total is not None else None
        self._write(
            status="partial_failed" if partial else "completed",
            stage="done",
            current=final_total,
            total=final_total,
            percent=100,
            message=message or ("任务完成（部分跳过）" if partial else "任务已完成"),
            metrics=metrics,
            force=True,
        )

    def fail(
        self,
        error_message: str,
        *,
        message: str | None = None,
        metrics: dict[str, Any] | None = None,
    ) -> None:
        self._write(
            status="failed",
            stage="failed",
            message=message or "任务执行失败",
            metrics=metrics,
            error_message=error_message,
            force=True,
        )

    def cancel(
        self,
        *,
        message: str | None = None,
        metrics: dict[str, Any] | None = None,
    ) -> None:
        self._write(
            status="cancelled",
            stage="cancelled",
            message=message or "任务已安全取消",
            metrics=metrics,
            force=True,
        )
