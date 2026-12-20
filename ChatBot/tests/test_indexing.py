"""Unit tests for the end-to-end knowledge file indexing pipeline."""

from __future__ import annotations

from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock
import uuid

from chatbot.service.embedding import EmbeddingError
from chatbot.service.service import (
    SummaryError,
    index_knowledge_file_record,
    summarize_document_preview,
)


def _record(
    *,
    name: str = "guide.md",
    status: str = "pending",
    chunks: int = 0,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        folder_id=uuid.uuid4(),
        name=name,
        storage_key="chatbot/alice/guide_abc123.md",
        storage_backend="r2",
        status=status,
        chunks=chunks,
        error=None,
        _metadata={"source": "upload"},
    )


class IndexingPipelineTests(unittest.IsolatedAsyncioTestCase):
    async def test_index_file_success_full_pipeline(self) -> None:
        rec = _record(name="guide.md")
        db = AsyncMock()
        db.get.return_value = rec

        storage = MagicMock()
        storage.get = AsyncMock(return_value=b"# Title\n\nHello world from R2 document.")

        embedder = MagicMock()
        embedder.embed_documents = AsyncMock(return_value=[[0.1, 0.2, 0.3, 0.4]])

        store = MagicMock()
        store.ensure_collection = AsyncMock()
        store.delete_by_file = AsyncMock()
        store.upsert_chunks = AsyncMock(return_value=1)

        summarizer = AsyncMock(return_value="Tom tat ngan gon tai lieu.")

        result = await index_knowledge_file_record(
            db,
            rec.id,
            storage_for_backend=lambda _backend: storage,
            embedding_service=embedder,
            vector_store=store,
            summarizer=summarizer,
        )

        self.assertEqual(result.status, "ready")
        self.assertEqual(result.chunks, 1)
        self.assertEqual(rec.status, "ready")
        self.assertEqual(rec.chunks, 1)
        self.assertEqual(
            rec._metadata,
            {"source": "upload", "summary": "Tom tat ngan gon tai lieu."},
        )
        self.assertIsNone(rec.error)
        summarizer.assert_awaited_once()
        storage.get.assert_awaited_once_with(rec.storage_key)
        embedder.embed_documents.assert_awaited_once()
        store.ensure_collection.assert_awaited_once()
        store.delete_by_file.assert_awaited_once_with(user_id=rec.user_id, file_id=rec.id)
        store.upsert_chunks.assert_awaited_once()
        self.assertEqual(db.commit.await_count, 2)

    async def test_missing_file_returns_missing_without_error(self) -> None:
        db = AsyncMock()
        db.get.return_value = None
        missing_id = uuid.uuid4()

        result = await index_knowledge_file_record(
            db,
            missing_id,
            vector_store=MagicMock(),
            embedding_service=MagicMock(),
        )
        self.assertEqual(result.status, "missing")
        self.assertEqual(result.chunks, 0)

    async def test_permanent_parse_error_marks_failed_without_raising(self) -> None:
        rec = _record(name="broken.pdf")
        db = AsyncMock()
        db.get.return_value = rec

        storage = MagicMock()
        storage.get = AsyncMock(return_value=b"not-a-valid-pdf")

        result = await index_knowledge_file_record(
            db,
            rec.id,
            storage_for_backend=lambda _backend: storage,
            embedding_service=MagicMock(),
            vector_store=MagicMock(),
        )
        self.assertEqual(result.status, "failed")
        self.assertEqual(rec.status, "failed")
        self.assertIsNotNone(rec.error)
        db.rollback.assert_awaited_once()

    async def test_transient_embedding_error_marks_failed_and_reraises_for_retry(self) -> None:
        rec = _record(name="notes.txt")
        db = AsyncMock()
        db.get.return_value = rec

        storage = MagicMock()
        storage.get = AsyncMock(return_value=b"Valid plain text content.")

        embedder = MagicMock()
        embedder.embed_documents = AsyncMock(side_effect=EmbeddingError("429 rate limit"))

        with self.assertRaises(EmbeddingError):
            await index_knowledge_file_record(
                db,
                rec.id,
                storage_for_backend=lambda _backend: storage,
                embedding_service=embedder,
                vector_store=MagicMock(),
                summarizer=AsyncMock(side_effect=SummaryError("llm unavailable")),
            )

        self.assertEqual(rec.status, "failed")
        self.assertIn("429 rate limit", rec.error)
        db.rollback.assert_awaited_once()

    async def test_summary_failure_does_not_fail_indexing(self) -> None:
        rec = _record(name="guide.md")
        db = AsyncMock()
        db.get.return_value = rec

        storage = MagicMock()
        storage.get = AsyncMock(return_value=b"# Title\n\nContent for embedding.")

        embedder = MagicMock()
        embedder.embed_documents = AsyncMock(return_value=[[0.1, 0.2, 0.3, 0.4]])

        store = MagicMock()
        store.ensure_collection = AsyncMock()
        store.delete_by_file = AsyncMock()
        store.upsert_chunks = AsyncMock(return_value=1)

        result = await index_knowledge_file_record(
            db,
            rec.id,
            storage_for_backend=lambda _backend: storage,
            embedding_service=embedder,
            vector_store=store,
            summarizer=AsyncMock(side_effect=SummaryError("timeout")),
        )
        self.assertEqual(result.status, "ready")
        self.assertNotIn("summary", rec._metadata)

    async def test_summarize_document_preview_cleans_think_tags(self) -> None:
        fake_llm = MagicMock()
        fake_llm.ainvoke = AsyncMock(
            return_value=SimpleNamespace(content="<think>plan</think>\nDay la ban tom tat.")
        )
        summary = await summarize_document_preview(
            "report.pdf", "Noi dung 3 trang dau.", llm=fake_llm
        )
        self.assertEqual(summary, "Day la ban tom tat.")

        bad_llm = MagicMock()
        bad_llm.ainvoke = AsyncMock(side_effect=RuntimeError("boom"))
        with self.assertRaises(SummaryError):
            await summarize_document_preview("report.pdf", "text", llm=bad_llm)


if __name__ == "__main__":
    unittest.main()
