"""Pydantic schemas for backend-neutral object storage results."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class StoredObject(BaseModel):
    model_config = ConfigDict(frozen=True)

    key: str
    backend: str
    size: int
    content_type: str | None = None


class ObjectHead(BaseModel):
    model_config = ConfigDict(frozen=True)

    size: int
    content_type: str | None = None


class UploadedPart(BaseModel):
    model_config = ConfigDict(frozen=True)

    part_number: int
    size: int
    etag: str
