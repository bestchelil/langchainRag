"""Celery 应用工厂：broker/backend 从 Settings 读取，JSON 序列化。

worker 启动（项目根目录执行）：
  python -m celery -A backend.app.core.celery_app:celery_app worker --loglevel=info --pool=solo
"""

from celery import Celery

from backend.app.config import get_settings

# 关键设计：Celery app 只在本模块创建，仅 main.py 与 worker 导入本模块；
# 任务模块 pipeline.py 用 @shared_task（不 import 本 app），测试导入 documents → pipeline
# 时不会触发读取 .env，保住「测试不依赖 backend/.env」的既有约定（见 tests/test_documents_api.py）。


def make_celery() -> Celery:
    settings = get_settings()
    app = Celery(
        "backend",
        broker=settings.celery_broker_url,
        backend=settings.celery_result_backend,
        include=[
            "backend.app.services.pipeline",
            "backend.app.services.kb_pipeline",
        ],  # worker 启动时导入并注册任务
    )

    app.conf.update(
        task_serializer="json",
        result_serializer="json",
        accept_content=["json"],
        timezone="UTC",
        enable_utc=True,
        # 入库任务含 embedding 网络调用、耗时长：确认后置（acks_late）+ 每次只预取 1 条，
        # 避免长任务卡住整个 worker 的预取队列。
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        worker_prefetch_multiplier=1,
        task_track_started=True,
    )
    return app


celery_app = make_celery()
# 让 @shared_task 的 .delay() 能找到这个 app（否则默认 app 会指向 amqp:// 连不上）
celery_app.set_default()
