"""CRUD operations for chat messages belonging to a user's chat session."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from chatbot.core.db.models import ChatMessage, ChatSession

VALID_MESSAGE_ROLES: frozenset[str] = frozenset({"user", "assistant", "system"})


class ChatMessageRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(
        self,
        *,
        session_id: UUID,
        user_id: UUID,
        role: str,
        content: str,
        sources: list[dict[str, Any]] | None = None,
    ) -> ChatMessage:
        if role not in VALID_MESSAGE_ROLES:
            raise ValueError(
                f"role must be one of: {', '.join(sorted(VALID_MESSAGE_ROLES))}"
            )
        if not isinstance(content, str) or not content.strip():
            raise ValueError("content cannot be empty")

        chat_session = await self.session.scalar(
            select(ChatSession).where(
                ChatSession.id == session_id,
                ChatSession.user_id == user_id,
            )
        )
        if chat_session is None:
            raise ValueError("session_id does not belong to user")

        message = ChatMessage(
            session_id=session_id,
            role=role,
            content=content,
            sources=sources,
        )
        self.session.add(message)
        chat_session.updated_at = datetime.now(timezone.utc)
        await self.session.flush()
        return message

    async def list_by_session(
        self,
        *,
        session_id: UUID,
        user_id: UUID,
        limit: int = 100,
        offset: int = 0,
    ) -> list[ChatMessage]:
        self._validate_page(limit=limit, offset=offset)
        result = await self.session.scalars(
            select(ChatMessage)
            .join(ChatSession, ChatMessage.session_id == ChatSession.id)
            .where(
                ChatMessage.session_id == session_id,
                ChatSession.user_id == user_id,
            )
            .order_by(ChatMessage.created_at.asc(), ChatMessage.id.asc())
            .limit(limit)
            .offset(offset)
        )
        return list(result.all())

    async def count_by_session(
        self,
        *,
        session_id: UUID,
        user_id: UUID,
    ) -> int:
        total = await self.session.scalar(
            select(func.count())
            .select_from(ChatMessage)
            .join(ChatSession, ChatMessage.session_id == ChatSession.id)
            .where(
                ChatMessage.session_id == session_id,
                ChatSession.user_id == user_id,
            )
        )
        return int(total or 0)

    async def list_recent(
        self,
        *,
        session_id: UUID,
        user_id: UUID,
        limit: int = 10,
    ) -> list[ChatMessage]:
        """Return the latest N messages ordered chronologically (oldest -> newest)."""
        if limit < 1:
            raise ValueError("limit must be positive")
        result = await self.session.scalars(
            select(ChatMessage)
            .join(ChatSession, ChatMessage.session_id == ChatSession.id)
            .where(
                ChatMessage.session_id == session_id,
                ChatSession.user_id == user_id,
            )
            .order_by(ChatMessage.created_at.desc(), ChatMessage.id.desc())
            .limit(limit)
        )
        return list(reversed(list(result.all())))

    async def delete_by_session(
        self,
        *,
        session_id: UUID,
        user_id: UUID,
    ) -> int:
        owned_id = await self.session.scalar(
            select(ChatSession.id).where(
                ChatSession.id == session_id,
                ChatSession.user_id == user_id,
            )
        )
        if owned_id is None:
            return 0
        result = await self.session.execute(
            delete(ChatMessage).where(ChatMessage.session_id == session_id)
        )
        await self.session.flush()
        return int(result.rowcount or 0)

    @staticmethod
    def _validate_page(*, limit: int, offset: int) -> None:
        if limit < 1 or offset < 0:
            raise ValueError("limit must be positive and offset must be non-negative")
