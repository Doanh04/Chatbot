"""Unit tests for Gemini embedding service."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock

from chatbot.core.config import Settings
from chatbot.service.embedding import EmbeddingError, EmbeddingService


def _settings(**overrides) -> Settings:
    defaults = {
        "_env_file": None,
        "db_password": "db",
        "gemini_api_key": "test-key",
        "embedding_provider": "gemini",
        "embedding_model": "gemini-embedding-2",
        "embedding_dimension": 4,
        "embedding_max_retries": 2,
        "embedding_timeout": 10,
    }
    defaults.update(overrides)
    return Settings(**defaults)


class EmbeddingServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_embed_documents_batches_and_validates_dimension(self) -> None:
        doc_client = MagicMock()
        doc_client.embed_documents.side_effect = [
            [[0.1, 0.2, 0.3, 0.4], [0.5, 0.6, 0.7, 0.8]],
            [[0.9, 1.0, 1.1, 1.2]],
        ]
        service = EmbeddingService(
            settings=_settings(),
            document_client=doc_client,
            retry_base_delay=0.0,
        )

        vectors = await service.embed_documents(["a", "b", "c"], batch_size=2)
        self.assertEqual(len(vectors), 3)
        self.assertEqual(doc_client.embed_documents.call_count, 2)
        self.assertEqual(
            doc_client.embed_documents.call_args_list[0].kwargs["output_dimensionality"],
            4,
        )
        self.assertEqual(await service.embed_documents([]), [])

    async def test_embed_query_retries_transient_errors(self) -> None:
        query_client = MagicMock()
        query_client.embed_query.side_effect = [
            RuntimeError("429 rate limit"),
            [0.25, 0.5, 0.75, 1.0],
        ]
        service = EmbeddingService(
            settings=_settings(),
            query_client=query_client,
            retry_base_delay=0.0,
        )

        vec = await service.embed_query("Xin chào")
        self.assertEqual(vec, [0.25, 0.5, 0.75, 1.0])
        self.assertEqual(query_client.embed_query.call_count, 2)

        with self.assertRaises(ValueError):
            await service.embed_query("   ")

    async def test_dimension_mismatch_and_missing_api_key(self) -> None:
        bad_client = MagicMock()
        bad_client.embed_query.return_value = [0.1, 0.2]
        service = EmbeddingService(
            settings=_settings(embedding_max_retries=0),
            query_client=bad_client,
            retry_base_delay=0.0,
        )
        with self.assertRaises(EmbeddingError):
            await service.embed_query("hello")

        no_key_service = EmbeddingService(
            settings=_settings(gemini_api_key=None),
            retry_base_delay=0.0,
        )
        with self.assertRaises(EmbeddingError):
            await no_key_service.embed_query("hello")


if __name__ == "__main__":
    unittest.main()
