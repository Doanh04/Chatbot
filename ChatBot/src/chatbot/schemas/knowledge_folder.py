"""Pydantic schemas for knowledge folder API requests and responses."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class FolderCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    description: str | None = None


class FolderUpdateRequest(BaseModel):
    name: str | None = Field(default=None, max_length=255)
    description: str | None = None


class FolderResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    user_id: UUID
    name: str
    description: str | None
    created_at: datetime
    updated_at: datetime


class FolderListResponse(BaseModel):
    items: list[FolderResponse]
    total: int
    limit: int
    offset: int
