"""Gemini embedding service with batching, dimension check, and retry backoff."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import Any

from langchain_google_genai import GoogleGenerativeAIEmbeddings

from chatbot.core.config import Settings, get_settings

DEFAULT_EMBED_BATCH_SIZE = 32


class EmbeddingError(RuntimeError):
    """Raised when embedding generation fails or is misconfigured."""


class EmbeddingService:
    """Generate dense vectors for document chunks and RAG queries via Gemini."""

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        document_client: Any | None = None,
        query_client: Any | None = None,
        retry_base_delay: float = 1.0,
    ) -> None:
        self._settings = settings or get_settings()
        self._document_client = document_client
        self._query_client = query_client
        self._retry_base_delay = retry_base_delay

    @property
    def model(self) -> str:
        return self._settings.embedding_model

    @property
    def dimension(self) -> int:
        return self._settings.embedding_dimension

    def _build_client(self, task_type: str) -> GoogleGenerativeAIEmbeddings:
        provider = self._settings.embedding_provider.strip().lower()
        if provider != "gemini":
            raise EmbeddingError(f"Unsupported embedding provider: {provider}")
        api_key = (
            self._settings.gemini_api_key.get_secret_value().strip()
            if self._settings.gemini_api_key is not None
            else ""
        )
        if not api_key:
            raise EmbeddingError("GEMINI_API_KEY is required for Gemini embeddings")

        return GoogleGenerativeAIEmbeddings(
            model=self._settings.embedding_model,
            google_api_key=api_key,
            task_type=task_type,
        )

    def _get_document_client(self) -> Any:
        if self._document_client is None:
            self._document_client = self._build_client("RETRIEVAL_DOCUMENT")
        return self._document_client

    def _get_query_client(self) -> Any:
        if self._query_client is None:
            self._query_client = self._build_client("RETRIEVAL_QUERY")
        return self._query_client

    async def _run_with_retry(self, fn: Any, *args: Any, **kwargs: Any) -> Any:
        max_retries = self._settings.embedding_max_retries
        last_exc: Exception | None = None
        for attempt in range(max_retries + 1):
            try:
                return await asyncio.wait_for(
                    asyncio.to_thread(fn, *args, **kwargs),
                    timeout=self._settings.embedding_timeout,
                )
            except Exception as exc:
                last_exc = exc
                if attempt >= max_retries:
                    break
                delay = self._retry_base_delay * (2**attempt)
                if delay > 0:
                    await asyncio.sleep(delay)
        raise EmbeddingError(f"Embedding request failed after retries: {last_exc}") from last_exc

    def _validate_vector(self, vector: Sequence[float]) -> list[float]:
        result = [float(v) for v in vector]
        if len(result) != self.dimension:
            raise EmbeddingError(
                f"Expected embedding dimension {self.dimension}, got {len(result)}"
            )
        return result

    async def embed_documents(
        self,
        texts: Sequence[str],
        *,
        batch_size: int = DEFAULT_EMBED_BATCH_SIZE,
    ) -> list[list[float]]:
        """Embed a sequence of document chunk texts in batches."""
        if batch_size < 1:
            raise ValueError("batch_size must be positive")
        if not texts:
            return []

        client = self._get_document_client()
        vectors: list[list[float]] = []

        for start in range(0, len(texts), batch_size):
            batch = list(texts[start : start + batch_size])
            raw_vectors = await self._run_with_retry(
                client.embed_documents,
                batch,
                output_dimensionality=self.dimension,
            )
            if len(raw_vectors) != len(batch):
                raise EmbeddingError(
                    f"Expected {len(batch)} embeddings, got {len(raw_vectors)}"
                )
            vectors.extend(self._validate_vector(vec) for vec in raw_vectors)

        return vectors

    async def embed_query(self, text: str) -> list[float]:
        """Embed a single user query for semantic retrieval."""
        cleaned = text.strip()
        if not cleaned:
            raise ValueError("Query text cannot be empty")

        client = self._get_query_client()
        raw_vector = await self._run_with_retry(
            client.embed_query,
            cleaned,
            output_dimensionality=self.dimension,
        )
        return self._validate_vector(raw_vector)
