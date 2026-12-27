"""Celery 应用工厂：broker/backend 从 Settings 读取，JSON 序列化。

worker 启动（项目根目录执行）：
  python -m celery -A backend.app.core.celery_app:celery_app worker --loglevel=info --pool=solo
"""

from celery import Celery

from backend.app.config import get_settings


def make_celery() -> Celery:
    settings = get_settings()
    app = Celery(
        "backend",
        broker=settings.celery_broker_url,
        backend=settings.celery_result_backend,
        include=[
            "backend.app.services.kb_pipeline",
            "backend.app.services.wiki.tasks",
            "backend.app.services.connectors.tasks",
        ],
    )

    app.conf.update(
        task_serializer="json",
        result_serializer="json",
        accept_content=["json"],
        timezone="UTC",
        enable_utc=True,
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        worker_prefetch_multiplier=1,
        # 长耗时全量图谱构建可能超过 1 小时，必须调高 Redis visibility_timeout 防止超时重投清库
        broker_transport_options={"visibility_timeout": 28800},
        task_track_started=True,
        beat_schedule={
            "connector-scheduled-sync-dispatch": {
                "task": "backend.app.services.connectors.tasks.dispatch_scheduled_connector_syncs",
                "schedule": 60.0,
            }
        },
    )
    return app


celery_app = make_celery()
celery_app.set_default()
