"""Unit tests for Redis URL config and Celery indexing worker setup."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch
import uuid

from chatbot.core.config import Settings
from chatbot.workers import INDEXING_QUEUE, celery_app, index_knowledge_file


class RedisConfigTests(unittest.TestCase):
    def test_redis_url_encodes_special_password_and_handles_no_password(self) -> None:
        with_pw = Settings(
            _env_file=None,
            db_password="db",
            redis_host="redis",
            redis_port=6379,
            redis_db=1,
            redis_password="p@ss:w/ord#1",
        )
        self.assertEqual(
            with_pw.redis_url,
            "redis://:p%40ss%3Aw%2Ford%231@redis:6379/1",
        )

        without_pw = Settings(
            _env_file=None,
            db_password="db",
            redis_host="localhost",
            redis_port=6379,
            redis_password=None,
        )
        self.assertEqual(without_pw.redis_url, "redis://localhost:6379/0")


class CeleryWorkerSetupTests(unittest.TestCase):
    def test_celery_app_configuration_and_task_registration(self) -> None:
        self.assertEqual(celery_app.conf.task_default_queue, INDEXING_QUEUE)
        self.assertTrue(celery_app.conf.task_acks_late)
        self.assertEqual(celery_app.conf.worker_prefetch_multiplier, 1)
        self.assertIn("chatbot.workers.tasks.index_knowledge_file", celery_app.tasks)

    def test_index_knowledge_file_validates_uuid(self) -> None:
        file_id = str(uuid.uuid4())
        expected = {"file_id": file_id, "status": "ready", "chunks": 2, "error": None}
        with patch(
            "chatbot.workers.tasks._run_indexing",
            new_callable=AsyncMock,
            return_value=expected,
        ) as mock_run:
            result = index_knowledge_file.run(file_id)

        self.assertEqual(result, expected)
        mock_run.assert_awaited_once_with(uuid.UUID(file_id))

        with self.assertRaises(ValueError):
            index_knowledge_file.run("not-a-uuid")


if __name__ == "__main__":
    unittest.main()
