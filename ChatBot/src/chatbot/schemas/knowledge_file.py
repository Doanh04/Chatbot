"""Pydantic schemas for knowledge file API requests and responses."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class FileUploadInput(BaseModel):
    model_config = ConfigDict(frozen=True)

    user_id: UUID
    username: str
    project: str
    filename: str
    content: bytes
    content_type: str | None = None
    folder_id: UUID | None = None


class FileUpdateRequest(BaseModel):
    name: str | None = Field(default=None, max_length=255)
    folder_id: UUID | None = None


class FileResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    user_id: UUID
    folder_id: UUID | None
    name: str
    storage_key: str
    storage_backend: str
    file_type: str | None
    file_size: int | None
    status: str
    chunks: int
    error: str | None
    metadata: dict[str, Any] | None = Field(default=None, validation_alias="_metadata")
    created_at: datetime
    updated_at: datetime


class FileListResponse(BaseModel):
    items: list[FileResponse]
    total: int
    limit: int
    offset: int


class FileDownloadUrlResponse(BaseModel):
    url: str
    expires_in: int
