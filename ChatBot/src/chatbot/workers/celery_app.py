"""Celery application configured with Redis broker for background indexing jobs."""

from __future__ import annotations

from celery import Celery

from chatbot.core.config import get_settings

INDEXING_QUEUE = "indexing"


def create_celery_app() -> Celery:
    settings = get_settings()
    app = Celery(
        "chatbot",
        broker=settings.redis_url,
        backend=settings.redis_url,
        include=["chatbot.workers.tasks"],
    )
    app.conf.update(
        task_serializer="json",
        result_serializer="json",
        accept_content=["json"],
        timezone="UTC",
        enable_utc=True,
        task_default_queue=INDEXING_QUEUE,
        task_routes={
            "chatbot.workers.tasks.index_knowledge_file": {"queue": INDEXING_QUEUE},
        },
        task_acks_late=True,
        worker_prefetch_multiplier=1,
        broker_connection_retry_on_startup=True,
    )
    return app


celery_app = create_celery_app()
