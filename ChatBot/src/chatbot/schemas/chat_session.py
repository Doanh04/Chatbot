"""Pydantic schemas for chat sessions, message history, and RAG Q&A."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class SessionCreateRequest(BaseModel):
    title: str | None = Field(default=None, max_length=255)
    folder_ids: list[UUID] = Field(default_factory=list)
    file_ids: list[UUID] = Field(default_factory=list)


class SessionUpdateRequest(BaseModel):
    title: str | None = Field(default=None, max_length=255)
    folder_ids: list[UUID] | None = None
    file_ids: list[UUID] | None = None


class SessionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    user_id: UUID
    title: str | None
    folder_ids: list[UUID] = Field(default_factory=list)
    file_ids: list[UUID] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class SessionListResponse(BaseModel):
    items: list[SessionResponse]
    total: int
    limit: int
    offset: int


class MessageSource(BaseModel):
    model_config = ConfigDict(frozen=True)

    file_id: UUID
    filename: str
    folder_id: UUID | None = None
    chunk_index: int
    headings: list[str] = Field(default_factory=list)
    score: float
    snippet: str


class ChatMessageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    session_id: UUID
    role: str
    content: str
    sources: list[MessageSource] | None = None
    created_at: datetime


class MessageListResponse(BaseModel):
    items: list[ChatMessageResponse]
    total: int
    limit: int
    offset: int


class AskRequest(BaseModel):
    question: str = Field(min_length=1)
    top_k: int = Field(default=5, ge=1, le=20)
    reasoning: bool = False


class AskResponse(BaseModel):
    session_id: UUID
    message_id: UUID
    question: str
    rewritten_question: str
    reply: str
    model: str
    sources: list[MessageSource] = Field(default_factory=list)
