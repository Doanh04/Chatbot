"""Unit tests for QdrantVectorStore collection setup, upsert, search, update, and delete."""

from __future__ import annotations

from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock
import uuid

from chatbot.core.config import Settings
from chatbot.schemas.vector_store import ChunkVectorRecord
from chatbot.service.vector_store import (
    QdrantVectorStore,
    VectorStoreError,
    make_chunk_point_id,
)


def _settings(**overrides) -> Settings:
    defaults = {
        "_env_file": None,
        "db_password": "db",
        "qdrant_collection": "knowledge_chunks",
        "embedding_dimension": 4,
    }
    defaults.update(overrides)
    return Settings(**defaults)


def _fake_qdrant_models() -> SimpleNamespace:
    return SimpleNamespace(
        Distance=SimpleNamespace(COSINE="Cosine"),
        KeywordIndexType=SimpleNamespace(KEYWORD="keyword"),
        PayloadSchemaType=SimpleNamespace(KEYWORD="keyword"),
        TextIndexType=SimpleNamespace(TEXT="text"),
        TokenizerType=SimpleNamespace(MULTILINGUAL="multilingual"),
        TextScoringType=SimpleNamespace(BM25="bm25"),
        Fusion=SimpleNamespace(RRF="rrf"),
        VectorParams=lambda **kw: SimpleNamespace(**kw),
        KeywordIndexParams=lambda **kw: SimpleNamespace(**kw),
        TextIndexParams=lambda **kw: SimpleNamespace(**kw),
        TextScoringParams=lambda **kw: SimpleNamespace(**kw),
        PointStruct=lambda **kw: SimpleNamespace(**kw),
        Prefetch=lambda **kw: SimpleNamespace(**kw),
        TextQuery=lambda **kw: SimpleNamespace(**kw),
        FusionQuery=lambda **kw: SimpleNamespace(**kw),
        Filter=lambda **kw: SimpleNamespace(**kw),
        FieldCondition=lambda **kw: SimpleNamespace(**kw),
        MatchValue=lambda **kw: SimpleNamespace(**kw),
        MatchAny=lambda **kw: SimpleNamespace(**kw),
        FilterSelector=lambda **kw: SimpleNamespace(**kw),
    )


class QdrantVectorStoreTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.user_id = uuid.uuid4()
        self.folder_id = uuid.uuid4()
        self.file_id = uuid.uuid4()
        self.qmodels = _fake_qdrant_models()

    def test_make_chunk_point_id_is_deterministic(self) -> None:
        p1 = make_chunk_point_id(self.file_id, 0)
        p2 = make_chunk_point_id(self.file_id, 0)
        p3 = make_chunk_point_id(self.file_id, 1)
        self.assertEqual(p1, p2)
        self.assertNotEqual(p1, p3)
        with self.assertRaises(ValueError):
            make_chunk_point_id(self.file_id, -1)

    async def test_ensure_collection_creates_collection_and_three_indexes(self) -> None:
        client = AsyncMock()
        client.collection_exists.return_value = False
        store = QdrantVectorStore(settings=_settings(), client=client, qdrant_models=self.qmodels)

        await store.ensure_collection()

        client.create_collection.assert_awaited_once()
        self.assertEqual(client.create_payload_index.await_count, 4)
        indexed_fields = [
            call.kwargs["field_name"]
            for call in client.create_payload_index.await_args_list
        ]
        self.assertEqual(indexed_fields, ["user_id", "folder_id", "file_id", "content"])
        content_schema = client.create_payload_index.await_args_list[3].kwargs["field_schema"]
        self.assertEqual(content_schema.tokenizer, "multilingual")
        self.assertEqual(content_schema.scoring.type, "bm25")

    async def test_ensure_collection_rejects_dimension_mismatch(self) -> None:
        client = AsyncMock()
        client.collection_exists.return_value = True
        client.get_collection.return_value = SimpleNamespace(
            config=SimpleNamespace(
                params=SimpleNamespace(vectors=SimpleNamespace(size=768))
            )
        )
        store = QdrantVectorStore(
            settings=_settings(embedding_dimension=4),
            client=client,
            qdrant_models=self.qmodels,
        )

        with self.assertRaises(VectorStoreError):
            await store.ensure_collection()

    async def test_upsert_search_update_and_delete(self) -> None:
        client = AsyncMock()
        store = QdrantVectorStore(settings=_settings(), client=client, qdrant_models=self.qmodels)

        records = [
            ChunkVectorRecord(
                user_id=self.user_id,
                folder_id=self.folder_id,
                file_id=self.file_id,
                filename="guide.pdf",
                chunk_index=i,
                word_count=650,
                mode="structured",
                headings=("I. Overview",),
                content=f"chunk {i}",
                vector=[0.1, 0.2, 0.3, 0.4],
            )
            for i in range(3)
        ]

        count = await store.upsert_chunks(records, batch_size=2)
        self.assertEqual(count, 3)
        self.assertEqual(client.upsert.await_count, 2)

        client.query_points.return_value = SimpleNamespace(
            points=[
                SimpleNamespace(
                    id=make_chunk_point_id(self.file_id, 0),
                    score=0.91,
                    payload={
                        "user_id": str(self.user_id),
                        "folder_id": str(self.folder_id),
                        "file_id": str(self.file_id),
                        "filename": "guide.pdf",
                        "chunk_index": 0,
                        "headings": ["I. Overview"],
                        "content": "chunk 0",
                    },
                )
            ]
        )
        hits = await store.search(
            user_id=self.user_id,
            query_vector=[0.1, 0.2, 0.3, 0.4],
            limit=5,
            folder_ids=[self.folder_id],
            file_ids=[self.file_id],
        )
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0].file_id, self.file_id)
        self.assertEqual(hits[0].headings, ("I. Overview",))

        query_filter = client.query_points.await_args.kwargs["query_filter"]
        self.assertEqual(query_filter.must[0].key, "user_id")
        self.assertEqual(query_filter.must[0].match.value, str(self.user_id))

        new_folder = uuid.uuid4()
        await store.update_file_folder(
            user_id=self.user_id,
            file_id=self.file_id,
            folder_id=new_folder,
        )
        client.set_payload.assert_awaited_once()
        self.assertEqual(
            client.set_payload.await_args.kwargs["payload"],
            {"folder_id": str(new_folder)},
        )

        client.collection_exists.return_value = True
        await store.delete_by_file(user_id=self.user_id, file_id=self.file_id)
        client.delete.assert_awaited_once()

        client.delete.reset_mock()
        client.collection_exists.return_value = False
        await store.delete_by_file(user_id=self.user_id, file_id=self.file_id)
        client.delete.assert_not_awaited()

        client.collection_exists.return_value = True
        await store.delete_by_folder(user_id=self.user_id, folder_id=self.folder_id)
        client.delete.assert_awaited_once()

    async def test_hybrid_search_uses_dense_and_bm25_prefetch_with_rrf(self) -> None:
        client = AsyncMock()
        client.query_points.return_value = SimpleNamespace(
            points=[
                SimpleNamespace(
                    id=make_chunk_point_id(self.file_id, 0),
                    score=0.5,
                    payload={
                        "user_id": str(self.user_id),
                        "folder_id": str(self.folder_id),
                        "file_id": str(self.file_id),
                        "filename": "guide.pdf",
                        "chunk_index": 0,
                        "headings": ["I. Overview"],
                        "content": "Quy dinh nghi phep nam",
                    },
                )
            ]
        )
        store = QdrantVectorStore(
            settings=_settings(),
            client=client,
            qdrant_models=self.qmodels,
        )

        hits = await store.hybrid_search(
            user_id=self.user_id,
            query_vector=[0.1, 0.2, 0.3, 0.4],
            query_text="nghi phep nam",
            limit=5,
            folder_ids=[self.folder_id],
        )

        self.assertEqual(len(hits), 1)
        kwargs = client.query_points.await_args.kwargs
        self.assertEqual(len(kwargs["prefetch"]), 2)
        self.assertEqual(kwargs["prefetch"][1].using, "content")
        self.assertEqual(kwargs["prefetch"][1].query.text, "nghi phep nam")
        self.assertEqual(kwargs["query"].fusion, "rrf")


if __name__ == "__main__":
    unittest.main()
