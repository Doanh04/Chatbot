"""Qdrant v1.20 vector store service for multi-tenant knowledge chunk retrieval."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any
from uuid import NAMESPACE_URL, UUID, uuid5

from chatbot.core.config import Settings, get_settings
from chatbot.schemas.vector_store import ChunkVectorRecord, VectorSearchHit

if TYPE_CHECKING:
    from qdrant_client import AsyncQdrantClient


def _load_qdrant_models() -> Any:
    from qdrant_client import models

    return models

DEFAULT_UPSERT_BATCH_SIZE = 64


class VectorStoreError(RuntimeError):
    """Raised when a Qdrant operation fails or collection configuration mismatches."""


def make_chunk_point_id(file_id: UUID, chunk_index: int) -> str:
    """Deterministic UUID point ID so re-indexing a file overwrites cleanly."""
    if chunk_index < 0:
        raise ValueError("chunk_index must be non-negative")
    return str(uuid5(NAMESPACE_URL, f"{file_id}:{chunk_index}"))


class QdrantVectorStore:
    """Async Qdrant client wrapper with strict per-user isolation and payload indexes."""

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        client: AsyncQdrantClient | None = None,
        qdrant_models: Any | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._client = client
        self._models = qdrant_models

    def _get_models(self) -> Any:
        if self._models is None:
            self._models = _load_qdrant_models()
        return self._models

    @property
    def collection_name(self) -> str:
        return self._settings.qdrant_collection

    @property
    def dimension(self) -> int:
        return self._settings.embedding_dimension

    def _get_client(self) -> Any:
        if self._client is None:
            from qdrant_client import AsyncQdrantClient

            api_key = (
                self._settings.qdrant_api_key.get_secret_value().strip()
                if self._settings.qdrant_api_key is not None
                else None
            ) or None
            self._client = AsyncQdrantClient(
                host=self._settings.qdrant_host,
                port=self._settings.qdrant_port,
                grpc_port=self._settings.qdrant_grpc_port,
                api_key=api_key,
            )
        return self._client

    async def close(self) -> None:
        if self._client is not None:
            await self._client.close()
            self._client = None

    async def ensure_collection(self) -> None:
        """Create the shared collection and payload indexes if not already present."""
        client = self._get_client()
        models = self._get_models()
        try:
            exists = await client.collection_exists(self.collection_name)
            if not exists:
                await client.create_collection(
                    collection_name=self.collection_name,
                    vectors_config=models.VectorParams(
                        size=self.dimension,
                        distance=models.Distance.COSINE,
                    ),
                )
            else:
                info = await client.get_collection(self.collection_name)
                existing_size = self._extract_vector_size(info)
                if existing_size is not None and existing_size != self.dimension:
                    raise VectorStoreError(
                        f"Collection '{self.collection_name}' vector size {existing_size} "
                        f"does not match EMBEDDING_DIMENSION={self.dimension}"
                    )

            await client.create_payload_index(
                collection_name=self.collection_name,
                field_name="user_id",
                field_schema=models.KeywordIndexParams(
                    type=models.KeywordIndexType.KEYWORD,
                    is_tenant=True,
                ),
            )
            await client.create_payload_index(
                collection_name=self.collection_name,
                field_name="folder_id",
                field_schema=models.PayloadSchemaType.KEYWORD,
            )
            await client.create_payload_index(
                collection_name=self.collection_name,
                field_name="file_id",
                field_schema=models.PayloadSchemaType.KEYWORD,
            )
            await client.create_payload_index(
                collection_name=self.collection_name,
                field_name="content",
                field_schema=models.TextIndexParams(
                    type=models.TextIndexType.TEXT,
                    tokenizer=models.TokenizerType.MULTILINGUAL,
                    lowercase=True,
                    scoring=models.TextScoringParams(
                        type=models.TextScoringType.BM25,
                    ),
                ),
                wait=True,
            )
        except VectorStoreError:
            raise
        except Exception as exc:
            raise VectorStoreError(
                f"Failed to ensure Qdrant collection '{self.collection_name}': {exc}"
            ) from exc

    async def upsert_chunks(
        self,
        records: Sequence[ChunkVectorRecord],
        *,
        batch_size: int = DEFAULT_UPSERT_BATCH_SIZE,
    ) -> int:
        """Upsert chunk vectors and metadata payloads into Qdrant in batches."""
        if batch_size < 1:
            raise ValueError("batch_size must be positive")
        if not records:
            return 0

        models = self._get_models()
        points: list[Any] = []
        for record in records:
            if len(record.vector) != self.dimension:
                raise VectorStoreError(
                    f"Vector dimension {len(record.vector)} does not match expected {self.dimension}"
                )
            points.append(
                models.PointStruct(
                    id=make_chunk_point_id(record.file_id, record.chunk_index),
                    vector=record.vector,
                    payload={
                        "user_id": str(record.user_id),
                        "folder_id": str(record.folder_id) if record.folder_id else None,
                        "file_id": str(record.file_id),
                        "filename": record.filename,
                        "chunk_index": record.chunk_index,
                        "word_count": record.word_count,
                        "mode": record.mode,
                        "headings": list(record.headings),
                        "content": record.content,
                    },
                )
            )

        client = self._get_client()
        try:
            for start in range(0, len(points), batch_size):
                batch = points[start : start + batch_size]
                await client.upsert(
                    collection_name=self.collection_name,
                    points=batch,
                    wait=True,
                )
        except Exception as exc:
            raise VectorStoreError(f"Failed to upsert chunks to Qdrant: {exc}") from exc

        return len(points)

    async def search(
        self,
        *,
        user_id: UUID,
        query_vector: list[float],
        limit: int = 5,
        folder_ids: Sequence[UUID] | None = None,
        file_ids: Sequence[UUID] | None = None,
        score_threshold: float | None = None,
    ) -> list[VectorSearchHit]:
        """Search top-k chunks scoped strictly to user_id and optional folder/file filters."""
        if limit < 1:
            raise ValueError("limit must be positive")
        if len(query_vector) != self.dimension:
            raise VectorStoreError(
                f"Query vector dimension {len(query_vector)} does not match expected {self.dimension}"
            )

        query_filter = self._build_search_filter(
            models=self._get_models(),
            user_id=user_id,
            folder_ids=folder_ids,
            file_ids=file_ids,
        )
        client = self._get_client()
        try:
            response = await client.query_points(
                collection_name=self.collection_name,
                query=query_vector,
                query_filter=query_filter,
                limit=limit,
                score_threshold=score_threshold,
                with_payload=True,
            )
        except Exception as exc:
            raise VectorStoreError(f"Qdrant search failed: {exc}") from exc

        return self._map_hits(response.points)

    async def hybrid_search(
        self,
        *,
        user_id: UUID,
        query_vector: list[float],
        query_text: str,
        limit: int = 5,
        folder_ids: Sequence[UUID] | None = None,
        file_ids: Sequence[UUID] | None = None,
        prefetch_limit: int | None = None,
    ) -> list[VectorSearchHit]:
        """Run dense + native BM25 payload full-text hybrid search fused with RRF."""
        cleaned_query = query_text.strip()
        if not cleaned_query:
            return await self.search(
                user_id=user_id,
                query_vector=query_vector,
                limit=limit,
                folder_ids=folder_ids,
                file_ids=file_ids,
            )

        if limit < 1:
            raise ValueError("limit must be positive")
        if len(query_vector) != self.dimension:
            raise VectorStoreError(
                f"Query vector dimension {len(query_vector)} does not match expected {self.dimension}"
            )

        models = self._get_models()
        query_filter = self._build_search_filter(
            models=models,
            user_id=user_id,
            folder_ids=folder_ids,
            file_ids=file_ids,
        )
        branch_limit = prefetch_limit if prefetch_limit is not None else max(limit * 4, 20)
        client = self._get_client()
        try:
            response = await client.query_points(
                collection_name=self.collection_name,
                prefetch=[
                    models.Prefetch(
                        query=query_vector,
                        filter=query_filter,
                        limit=branch_limit,
                    ),
                    models.Prefetch(
                        query=models.TextQuery(text=cleaned_query),
                        using="content",
                        filter=query_filter,
                        limit=branch_limit,
                    ),
                ],
                query=models.FusionQuery(fusion=models.Fusion.RRF),
                limit=limit,
                with_payload=True,
            )
        except Exception as exc:
            raise VectorStoreError(f"Qdrant hybrid search failed: {exc}") from exc

        return self._map_hits(response.points)

    @staticmethod
    def _map_hits(points: Sequence[Any]) -> list[VectorSearchHit]:
        hits: list[VectorSearchHit] = []
        for point in points:
            payload = point.payload or {}
            raw_folder = payload.get("folder_id")
            hits.append(
                VectorSearchHit(
                    point_id=str(point.id),
                    score=float(point.score),
                    file_id=UUID(str(payload["file_id"])),
                    folder_id=UUID(str(raw_folder)) if raw_folder else None,
                    filename=str(payload.get("filename", "")),
                    chunk_index=int(payload.get("chunk_index", 0)),
                    headings=tuple(payload.get("headings") or ()),
                    content=str(payload.get("content", "")),
                )
            )
        return hits

    async def update_file_folder(
        self,
        *,
        user_id: UUID,
        file_id: UUID,
        folder_id: UUID | None,
    ) -> None:
        """Update folder_id payload for all chunks of a file without re-embedding."""
        client = self._get_client()
        models = self._get_models()
        file_filter = self._file_filter(models=models, user_id=user_id, file_id=file_id)
        try:
            await client.set_payload(
                collection_name=self.collection_name,
                payload={"folder_id": str(folder_id) if folder_id else None},
                points=models.FilterSelector(filter=file_filter),
                wait=True,
            )
        except Exception as exc:
            raise VectorStoreError(
                f"Failed to update folder_id for file '{file_id}': {exc}"
            ) from exc

    async def delete_by_file(self, *, user_id: UUID, file_id: UUID) -> None:
        """Delete all chunk points belonging to a user's file."""
        client = self._get_client()
        models = self._get_models()
        file_filter = self._file_filter(models=models, user_id=user_id, file_id=file_id)
        try:
            if not await client.collection_exists(self.collection_name):
                return
            await client.delete(
                collection_name=self.collection_name,
                points_selector=models.FilterSelector(filter=file_filter),
                wait=True,
            )
        except Exception as exc:
            raise VectorStoreError(
                f"Failed to delete vectors for file '{file_id}': {exc}"
            ) from exc

    async def delete_by_folder(self, *, user_id: UUID, folder_id: UUID) -> None:
        """Delete all chunk points belonging to a user's folder."""
        client = self._get_client()
        models = self._get_models()
        folder_filter = models.Filter(
            must=[
                models.FieldCondition(
                    key="user_id",
                    match=models.MatchValue(value=str(user_id)),
                ),
                models.FieldCondition(
                    key="folder_id",
                    match=models.MatchValue(value=str(folder_id)),
                ),
            ]
        )
        try:
            if not await client.collection_exists(self.collection_name):
                return
            await client.delete(
                collection_name=self.collection_name,
                points_selector=models.FilterSelector(filter=folder_filter),
                wait=True,
            )
        except Exception as exc:
            raise VectorStoreError(
                f"Failed to delete vectors for folder '{folder_id}': {exc}"
            ) from exc

    @staticmethod
    def _file_filter(*, models: Any, user_id: UUID, file_id: UUID) -> Any:
        return models.Filter(
            must=[
                models.FieldCondition(
                    key="user_id",
                    match=models.MatchValue(value=str(user_id)),
                ),
                models.FieldCondition(
                    key="file_id",
                    match=models.MatchValue(value=str(file_id)),
                ),
            ]
        )

    @staticmethod
    def _build_search_filter(
        *,
        models: Any,
        user_id: UUID,
        folder_ids: Sequence[UUID] | None = None,
        file_ids: Sequence[UUID] | None = None,
    ) -> Any:
        must: list[Any] = [
            models.FieldCondition(
                key="user_id",
                match=models.MatchValue(value=str(user_id)),
            )
        ]

        scope_conditions: list[Any] = []
        if folder_ids:
            scope_conditions.append(
                models.FieldCondition(
                    key="folder_id",
                    match=models.MatchAny(any=[str(fid) for fid in folder_ids]),
                )
            )
        if file_ids:
            scope_conditions.append(
                models.FieldCondition(
                    key="file_id",
                    match=models.MatchAny(any=[str(fid) for fid in file_ids]),
                )
            )

        if len(scope_conditions) == 1:
            must.append(scope_conditions[0])
        elif len(scope_conditions) > 1:
            must.append(models.Filter(should=scope_conditions))

        return models.Filter(must=must)

    @staticmethod
    def _extract_vector_size(collection_info: Any) -> int | None:
        config = getattr(collection_info, "config", None)
        params = getattr(config, "params", None)
        vectors = getattr(params, "vectors", None)
        size = getattr(vectors, "size", None)
        return int(size) if isinstance(size, int) else None
