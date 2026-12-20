"""CRUD operations for chat sessions and their linked knowledge folders/files."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from chatbot.core.db.models import ChatSession, KnowledgeFile, KnowledgeFolder


class ChatSessionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(
        self,
        *,
        user_id: UUID,
        title: str | None = None,
        folder_ids: Sequence[UUID] | None = None,
        file_ids: Sequence[UUID] | None = None,
    ) -> ChatSession:
        clean_title = self._normalize_title(title)
        folders = await self._load_owned_folders(user_id=user_id, folder_ids=folder_ids)
        files = await self._load_owned_files(user_id=user_id, file_ids=file_ids)

        chat_session = ChatSession(
            user_id=user_id,
            title=clean_title,
            folders=folders,
            files=files,
        )
        self.session.add(chat_session)
        await self.session.flush()
        return chat_session

    async def get_by_id(
        self,
        *,
        session_id: UUID,
        user_id: UUID,
    ) -> ChatSession | None:
        return await self.session.scalar(
            select(ChatSession)
            .options(
                selectinload(ChatSession.folders),
                selectinload(ChatSession.files),
            )
            .where(
                ChatSession.id == session_id,
                ChatSession.user_id == user_id,
            )
        )

    async def list_by_user(
        self,
        *,
        user_id: UUID,
        limit: int = 50,
        offset: int = 0,
        search: str | None = None,
    ) -> list[ChatSession]:
        self._validate_page(limit=limit, offset=offset)
        stmt = (
            select(ChatSession)
            .options(
                selectinload(ChatSession.folders),
                selectinload(ChatSession.files),
            )
            .where(ChatSession.user_id == user_id)
        )
        if search is not None and search.strip():
            stmt = stmt.where(ChatSession.title.ilike(f"%{search.strip()}%"))
        result = await self.session.scalars(
            stmt.order_by(ChatSession.updated_at.desc(), ChatSession.id.desc())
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
            .select_from(ChatSession)
            .where(ChatSession.user_id == user_id)
        )
        if search is not None and search.strip():
            stmt = stmt.where(ChatSession.title.ilike(f"%{search.strip()}%"))
        total = await self.session.scalar(stmt)
        return int(total or 0)

    async def update(
        self,
        *,
        session_id: UUID,
        user_id: UUID,
        changes: Mapping[str, Any],
    ) -> ChatSession | None:
        allowed = {"title", "folder_ids", "file_ids"}
        invalid_fields = changes.keys() - allowed
        if invalid_fields:
            raise ValueError(f"Cannot update fields: {', '.join(sorted(invalid_fields))}")

        chat_session = await self.get_by_id(session_id=session_id, user_id=user_id)
        if chat_session is None:
            return None

        if "title" in changes:
            chat_session.title = self._normalize_title(changes["title"])
        if "folder_ids" in changes:
            chat_session.folders = await self._load_owned_folders(
                user_id=user_id,
                folder_ids=changes["folder_ids"],
            )
        if "file_ids" in changes:
            chat_session.files = await self._load_owned_files(
                user_id=user_id,
                file_ids=changes["file_ids"],
            )

        chat_session.updated_at = datetime.now(timezone.utc)
        await self.session.flush()
        return chat_session

    async def delete(self, *, session_id: UUID, user_id: UUID) -> bool:
        chat_session = await self.get_by_id(session_id=session_id, user_id=user_id)
        if chat_session is None:
            return False
        await self.session.delete(chat_session)
        await self.session.flush()
        return True

    async def _load_owned_folders(
        self,
        *,
        user_id: UUID,
        folder_ids: Sequence[UUID] | None,
    ) -> list[KnowledgeFolder]:
        if not folder_ids:
            return []
        unique_ids = list(dict.fromkeys(folder_ids))
        result = await self.session.scalars(
            select(KnowledgeFolder).where(
                KnowledgeFolder.id.in_(unique_ids),
                KnowledgeFolder.user_id == user_id,
            )
        )
        folders = list(result.all())
        if len(folders) != len(unique_ids):
            raise ValueError("One or more folder_ids do not belong to user")
        return folders

    async def _load_owned_files(
        self,
        *,
        user_id: UUID,
        file_ids: Sequence[UUID] | None,
    ) -> list[KnowledgeFile]:
        if not file_ids:
            return []
        unique_ids = list(dict.fromkeys(file_ids))
        result = await self.session.scalars(
            select(KnowledgeFile).where(
                KnowledgeFile.id.in_(unique_ids),
                KnowledgeFile.user_id == user_id,
            )
        )
        files = list(result.all())
        if len(files) != len(unique_ids):
            raise ValueError("One or more file_ids do not belong to user")
        return files

    @staticmethod
    def _validate_page(*, limit: int, offset: int) -> None:
        if limit < 1 or offset < 0:
            raise ValueError("limit must be positive and offset must be non-negative")

    @staticmethod
    def _normalize_title(title: str | None) -> str | None:
        if title is None:
            return None
        if not isinstance(title, str):
            raise ValueError("title must be a string")
        cleaned = title.strip()
        if not cleaned:
            return None
        if len(cleaned) > 255:
            raise ValueError("title must contain at most 255 characters")
        return cleaned
