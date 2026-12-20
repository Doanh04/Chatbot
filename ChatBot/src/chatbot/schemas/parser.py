"""Pydantic schemas for parsed document output."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ParsedDocument(BaseModel):
    model_config = ConfigDict(frozen=True)

    filename: str
    extension: str
    text: str
    preview_text: str = ""
    page_count: int | None = None
    char_count: int
