"""Business logic for knowledge folder lifecycle operations."""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from chatbot.core.db.models import KnowledgeFile
from chatbot.core.repositories import KnowledgeFolderRepository
from chatbot.service.storage import ObjectStorage
from chatbot.service.vector_store import QdrantVectorStore


async def delete_knowledge_folder(
    db: AsyncSession,
    storage_for_backend: Callable[[str | None], ObjectStorage],
    *,
    folder_id: UUID,
    user_id: UUID,
    vector_store: QdrantVectorStore | None = None,
) -> bool:
    """Delete all stored files on R2, vectors in Qdrant, then the folder (and files) in DB."""
    folder_repo = KnowledgeFolderRepository(db)
    folder = await folder_repo.get_by_id(folder_id=folder_id, user_id=user_id)
    if folder is None:
        return False

    files = list(
        (
            await db.scalars(
                select(KnowledgeFile).where(
                    KnowledgeFile.folder_id == folder_id,
                    KnowledgeFile.user_id == user_id,
                )
            )
        ).all()
    )

    for file_record in files:
        storage = storage_for_backend(file_record.storage_backend)
        await storage.delete(file_record.storage_key)

    owns_store = vector_store is None
    store = vector_store or QdrantVectorStore()
    try:
        await store.delete_by_folder(user_id=user_id, folder_id=folder_id)
    finally:
        if owns_store:
            await store.close()

    try:
        await folder_repo.delete(folder_id=folder_id, user_id=user_id)
        await db.commit()
    except Exception:
        await db.rollback()
        raise

    return True
