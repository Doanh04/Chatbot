"""Pydantic schemas for Qdrant vector records and semantic search hits."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class ChunkVectorRecord(BaseModel):
    model_config = ConfigDict(frozen=True)

    user_id: UUID
    folder_id: UUID | None = None
    file_id: UUID
    filename: str
    chunk_index: int
    word_count: int
    mode: Literal["structured", "unstructured"] = "unstructured"
    headings: tuple[str, ...] = ()
    content: str
    vector: list[float]


class VectorSearchHit(BaseModel):
    model_config = ConfigDict(frozen=True)

    point_id: str
    score: float
    file_id: UUID
    folder_id: UUID | None = None
    filename: str
    chunk_index: int
    headings: tuple[str, ...] = ()
    content: str
