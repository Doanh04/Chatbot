"""End-to-end document indexing pipeline: R2 -> Parse -> Chunk -> Embed -> Qdrant."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import logging
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from chatbot.core.db.models import KnowledgeFile
from chatbot.schemas.indexing import IndexingResult
from chatbot.schemas.vector_store import ChunkVectorRecord
from chatbot.service.chunking import chunk_text
from chatbot.service.embedding import EmbeddingService
from chatbot.service.parser import DocumentParseError, parse_document
from chatbot.service.storage import ObjectStorage
from chatbot.service.vector_store import QdrantVectorStore

logger = logging.getLogger(__name__)

_MAX_ERROR_LENGTH = 1000


async def index_knowledge_file_record(
    db: AsyncSession,
    file_id: UUID,
    *,
    storage_for_backend: Callable[[str | None], ObjectStorage] = ObjectStorage.for_backend,
    embedding_service: EmbeddingService | None = None,
    vector_store: QdrantVectorStore | None = None,
) -> IndexingResult:
    """Download a file from storage, parse, chunk, embed, and upsert into Qdrant."""
    record = await db.get(KnowledgeFile, file_id)
    if record is None:
        logger.warning("KnowledgeFile %s not found; skipping indexing", file_id)
        return IndexingResult(file_id=file_id, status="missing", chunks=0)

    record.status = "processing"
    record.error = None
    await db.commit()

    owns_store = vector_store is None
    store = vector_store or QdrantVectorStore()
    embedder = embedding_service or EmbeddingService()

    try:
        storage = storage_for_backend(record.storage_backend)
        content = await storage.get(record.storage_key)

        parsed = await asyncio.to_thread(parse_document, record.name, content)
        chunks = await asyncio.to_thread(chunk_text, parsed.text)
        if not chunks:
            raise DocumentParseError("No chunks produced from document")

        vectors = await embedder.embed_documents([chunk.content for chunk in chunks])
        vector_records = [
            ChunkVectorRecord(
                user_id=record.user_id,
                folder_id=record.folder_id,
                file_id=record.id,
                filename=record.name,
                chunk_index=chunk.index,
                word_count=chunk.word_count,
                mode=chunk.mode,
                headings=chunk.headings,
                content=chunk.content,
                vector=vector,
            )
            for chunk, vector in zip(chunks, vectors, strict=True)
        ]

        await store.ensure_collection()
        await store.delete_by_file(user_id=record.user_id, file_id=record.id)
        await store.upsert_chunks(vector_records)

        record.status = "ready"
        record.chunks = len(chunks)
        record.error = None
        await db.commit()
        logger.info("Indexed KnowledgeFile %s (%d chunks)", record.id, len(chunks))
        return IndexingResult(file_id=record.id, status="ready", chunks=len(chunks))

    except DocumentParseError as exc:
        # Permanent content/format error: mark failed without triggering Celery retries.
        error_text = str(exc)[:_MAX_ERROR_LENGTH]
        await db.rollback()
        record = await db.get(KnowledgeFile, file_id)
        if record is not None:
            record.status = "failed"
            record.error = error_text
            await db.commit()
        logger.warning("Permanent parse failure for KnowledgeFile %s: %s", file_id, error_text)
        return IndexingResult(file_id=file_id, status="failed", chunks=0, error=error_text)

    except Exception as exc:
        error_text = str(exc)[:_MAX_ERROR_LENGTH]
        await db.rollback()
        record = await db.get(KnowledgeFile, file_id)
        if record is not None:
            record.status = "failed"
            record.error = error_text
            await db.commit()
        logger.exception("Indexing failed for KnowledgeFile %s", file_id)
        raise

    finally:
        if owns_store:
            await store.close()
