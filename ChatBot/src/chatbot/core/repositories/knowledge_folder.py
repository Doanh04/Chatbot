"""CRUD operations for knowledge folders owned by a user."""

from __future__ import annotations

from collections.abc import Mapping
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from chatbot.core.db.models import KnowledgeFolder


class KnowledgeFolderRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(
        self,
        *,
        user_id: UUID,
        name: str,
        description: str | None = None,
    ) -> KnowledgeFolder:
        clean_name = self._normalize_name(name)
        folder = KnowledgeFolder(
            user_id=user_id,
            name=clean_name,
            description=description,
        )
        self.session.add(folder)
        await self.session.flush()
        return folder

    async def get_by_id(self, *, folder_id: UUID, user_id: UUID) -> KnowledgeFolder | None:
        result = await self.session.execute(
            select(KnowledgeFolder).where(
                KnowledgeFolder.id == folder_id,
                KnowledgeFolder.user_id == user_id,
            )
        )
        return result.scalar_one_or_none()

    async def exists_by_name(
        self,
        *,
        user_id: UUID,
        name: str,
        exclude_folder_id: UUID | None = None,
    ) -> bool:
        clean_name = self._normalize_name(name)
        stmt = select(KnowledgeFolder.id).where(
            KnowledgeFolder.user_id == user_id,
            func.lower(KnowledgeFolder.name) == clean_name.lower(),
        )
        if exclude_folder_id is not None:
            stmt = stmt.where(KnowledgeFolder.id != exclude_folder_id)
        existing_id = await self.session.scalar(stmt.limit(1))
        return existing_id is not None

    async def list_by_user(
        self,
        *,
        user_id: UUID,
        limit: int = 100,
        offset: int = 0,
        search: str | None = None,
    ) -> list[KnowledgeFolder]:
        if limit < 1 or offset < 0:
            raise ValueError("limit must be positive and offset must be non-negative")
        stmt = select(KnowledgeFolder).where(KnowledgeFolder.user_id == user_id)
        if search is not None and search.strip():
            stmt = stmt.where(KnowledgeFolder.name.ilike(f"%{search.strip()}%"))
        result = await self.session.scalars(
            stmt.order_by(KnowledgeFolder.created_at.desc(), KnowledgeFolder.id.desc())
            .limit(limit)
            .offset(offset)
        )
        return list(result.all())

    async def count_by_user(
        self,
        *,
        user_id: UUID,
        search: str | None = None,
    ) -> int:
        stmt = (
            select(func.count())
            .select_from(KnowledgeFolder)
            .where(KnowledgeFolder.user_id == user_id)
        )
        if search is not None and search.strip():
            stmt = stmt.where(KnowledgeFolder.name.ilike(f"%{search.strip()}%"))
        total = await self.session.scalar(stmt)
        return int(total or 0)

    async def update(
        self,
        *,
        folder_id: UUID,
        user_id: UUID,
        changes: Mapping[str, str | None],
    ) -> KnowledgeFolder | None:
        invalid_fields = changes.keys() - {"name", "description"}
        if invalid_fields:
            raise ValueError(f"Cannot update fields: {', '.join(sorted(invalid_fields))}")

        normalized_changes: dict[str, str | None] = dict(changes)
        if "name" in normalized_changes:
            normalized_changes["name"] = self._normalize_name(normalized_changes["name"])

        folder = await self.get_by_id(folder_id=folder_id, user_id=user_id)
        if folder is None:
            return None
        for field, value in normalized_changes.items():
            setattr(folder, field, value)
        await self.session.flush()
        return folder

    async def delete(self, *, folder_id: UUID, user_id: UUID) -> bool:
        folder = await self.get_by_id(folder_id=folder_id, user_id=user_id)
        if folder is None:
            return False
        await self.session.delete(folder)
        await self.session.flush()
        return True

    @staticmethod
    def _normalize_name(name: str | None) -> str:
        if name is None:
            raise ValueError("name must contain 1 to 255 characters")
        cleaned = name.strip()
        if not cleaned or len(cleaned) > 255:
            raise ValueError("name must contain 1 to 255 characters")
        return cleaned
