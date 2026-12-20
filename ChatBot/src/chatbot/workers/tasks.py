"""Celery background tasks for indexing uploaded knowledge files."""

from __future__ import annotations

import asyncio
import logging
from typing import Any
import uuid

from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from chatbot.core.config import get_settings
from chatbot.service.indexing import index_knowledge_file_record
from chatbot.workers.celery_app import INDEXING_QUEUE, celery_app

logger = logging.getLogger(__name__)


async def _run_indexing(file_id: uuid.UUID) -> dict[str, Any]:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, echo=False, pool_pre_ping=True)
    session_factory = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        async with session_factory() as db:
            result = await index_knowledge_file_record(db, file_id)
            return result.model_dump(mode="json")
    finally:
        await engine.dispose()


@celery_app.task(
    bind=True,
    name="chatbot.workers.tasks.index_knowledge_file",
    queue=INDEXING_QUEUE,
    autoretry_for=(Exception,),
    dont_autoretry_for=(ValueError,),
    retry_backoff=True,
    max_retries=3,
)
def index_knowledge_file(self, file_id: str) -> dict[str, Any]:
    """Download a knowledge file from R2, parse, chunk, embed, and upsert into Qdrant."""
    parsed_id = uuid.UUID(file_id)
    logger.info("Starting indexing task for knowledge_file=%s", parsed_id)
    return asyncio.run(_run_indexing(parsed_id))
