"""Pydantic schemas for structured and unstructured text chunking."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, model_validator

MIN_STRUCTURED_WORDS = 600
MAX_STRUCTURED_WORDS = 1800
UNSTRUCTURED_CHUNK_WORDS = 600
UNSTRUCTURED_OVERLAP_WORDS = 120


class ChunkingConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    min_structured_words: int = MIN_STRUCTURED_WORDS
    max_structured_words: int = MAX_STRUCTURED_WORDS
    unstructured_chunk_words: int = UNSTRUCTURED_CHUNK_WORDS
    unstructured_overlap_words: int = UNSTRUCTURED_OVERLAP_WORDS
    min_headings_for_structured: int = 2

    @model_validator(mode="after")
    def _validate_bounds(self) -> ChunkingConfig:
        if self.min_structured_words < 1:
            raise ValueError("min_structured_words must be positive")
        if self.max_structured_words <= self.min_structured_words:
            raise ValueError("max_structured_words must be greater than min_structured_words")
        if self.unstructured_chunk_words < 1:
            raise ValueError("unstructured_chunk_words must be positive")
        if not (0 <= self.unstructured_overlap_words < self.unstructured_chunk_words):
            raise ValueError(
                "unstructured_overlap_words must be >= 0 and < unstructured_chunk_words"
            )
        if self.min_headings_for_structured < 1:
            raise ValueError("min_headings_for_structured must be positive")
        return self


class TextSection(BaseModel):
    model_config = ConfigDict(frozen=True)

    heading: str | None = None
    text: str
    word_count: int


class TextChunk(BaseModel):
    model_config = ConfigDict(frozen=True)

    index: int
    content: str
    word_count: int
    headings: tuple[str, ...] = ()
    mode: Literal["structured", "unstructured"] = "unstructured"
