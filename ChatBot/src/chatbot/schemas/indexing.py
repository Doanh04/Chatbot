"""Pydantic schemas for background document indexing results."""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, ConfigDict


class IndexingResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    file_id: UUID
    status: str
    chunks: int = 0
    error: str | None = None
