"""Unit tests for ChatSessionRepository and ChatMessageRepository."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock
import uuid

from chatbot.core.db.models import ChatSession, KnowledgeFile, KnowledgeFolder
from chatbot.core.repositories import ChatMessageRepository, ChatSessionRepository


class ChatSessionRepositoryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.user_id = uuid.uuid4()
        self.session_id = uuid.uuid4()
        self.folder_id = uuid.uuid4()
        self.file_id = uuid.uuid4()

    async def test_create_with_owned_folders_and_files(self) -> None:
        folder = KnowledgeFolder(id=self.folder_id, user_id=self.user_id, name="Docs")
        kfile = KnowledgeFile(
            id=self.file_id,
            user_id=self.user_id,
            name="a.pdf",
            storage_key="chatbot/alice/a.pdf",
            storage_backend="r2",
        )
        folders_res = MagicMock()
        folders_res.all.return_value = [folder]
        files_res = MagicMock()
        files_res.all.return_value = [kfile]

        db = AsyncMock()
        db.add = MagicMock()
        db.scalars.side_effect = [folders_res, files_res]

        repo = ChatSessionRepository(db)
        created = await repo.create(
            user_id=self.user_id,
            title="  Hoi dap tai lieu  ",
            folder_ids=[self.folder_id, self.folder_id],
            file_ids=[self.file_id],
        )

        self.assertEqual(created.title, "Hoi dap tai lieu")
        self.assertEqual(created.user_id, self.user_id)
        self.assertEqual(created.folders, [folder])
        self.assertEqual(created.files, [kfile])
        db.add.assert_called_once_with(created)
        db.flush.assert_awaited_once()

    async def test_create_rejects_foreign_folder_or_long_title(self) -> None:
        empty_res = MagicMock()
        empty_res.all.return_value = []
        db = AsyncMock()
        db.scalars.return_value = empty_res

        repo = ChatSessionRepository(db)
        with self.assertRaises(ValueError):
            await repo.create(user_id=self.user_id, folder_ids=[self.folder_id])
        with self.assertRaises(ValueError):
            await repo.create(user_id=self.user_id, title="x" * 256)

    async def test_update_list_count_and_delete(self) -> None:
        existing = ChatSession(id=self.session_id, user_id=self.user_id, title="Old")
        folder = KnowledgeFolder(id=self.folder_id, user_id=self.user_id, name="Docs")

        folder_res = MagicMock()
        folder_res.all.return_value = [folder]
        list_res = MagicMock()
        list_res.all.return_value = [existing]

        db = AsyncMock()
        db.scalar.side_effect = [existing, 1, existing]
        db.scalars.side_effect = [folder_res, list_res]

        repo = ChatSessionRepository(db)
        updated = await repo.update(
            session_id=self.session_id,
            user_id=self.user_id,
            changes={"title": "  New Title ", "folder_ids": [self.folder_id]},
        )
        self.assertIsNotNone(updated)
        self.assertEqual(updated.title, "New Title")
        self.assertEqual(updated.folders, [folder])

        with self.assertRaises(ValueError):
            await repo.update(
                session_id=self.session_id,
                user_id=self.user_id,
                changes={"user_id": uuid.uuid4()},
            )

        self.assertEqual(await repo.count_by_user(user_id=self.user_id, search="New"), 1)
        items = await repo.list_by_user(user_id=self.user_id, limit=10, offset=0)
        self.assertEqual(items, [existing])

        deleted = await repo.delete(session_id=self.session_id, user_id=self.user_id)
        self.assertTrue(deleted)
        db.delete.assert_awaited_once_with(existing)


class ChatMessageRepositoryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.user_id = uuid.uuid4()
        self.session_id = uuid.uuid4()

    async def test_create_message_and_validation(self) -> None:
        chat_session = SimpleNamespace(
            id=self.session_id,
            user_id=self.user_id,
            updated_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        )
        db = AsyncMock()
        db.add = MagicMock()
        db.scalar.return_value = chat_session

        repo = ChatMessageRepository(db)
        msg = await repo.create(
            session_id=self.session_id,
            user_id=self.user_id,
            role="assistant",
            content="Day la cau tra loi.",
            sources=[{"file_id": str(uuid.uuid4()), "chunk_index": 0}],
        )

        self.assertEqual(msg.role, "assistant")
        self.assertEqual(msg.content, "Day la cau tra loi.")
        self.assertGreater(chat_session.updated_at.year, 2026 - 1)
        db.add.assert_called_once_with(msg)
        db.flush.assert_awaited_once()

        with self.assertRaises(ValueError):
            await repo.create(
                session_id=self.session_id,
                user_id=self.user_id,
                role="invalid",
                content="hi",
            )
        with self.assertRaises(ValueError):
            await repo.create(
                session_id=self.session_id,
                user_id=self.user_id,
                role="user",
                content="   ",
            )

        db.scalar.return_value = None
        with self.assertRaises(ValueError):
            await repo.create(
                session_id=self.session_id,
                user_id=self.user_id,
                role="user",
                content="hi",
            )

    async def test_list_recent_reverses_to_chronological_order_and_delete(self) -> None:
        m_old = SimpleNamespace(id=uuid.uuid4(), role="user", content="first")
        m_new = SimpleNamespace(id=uuid.uuid4(), role="assistant", content="second")

        recent_res = MagicMock()
        recent_res.all.return_value = [m_new, m_old]  # DESC from DB

        db = AsyncMock()
        db.scalars.return_value = recent_res
        db.scalar.side_effect = [2, self.session_id]
        db.execute.return_value = SimpleNamespace(rowcount=2)

        repo = ChatMessageRepository(db)
        recent = await repo.list_recent(
            session_id=self.session_id,
            user_id=self.user_id,
            limit=10,
        )
        self.assertEqual(recent, [m_old, m_new])
        self.assertEqual(
            await repo.count_by_session(session_id=self.session_id, user_id=self.user_id),
            2,
        )
        removed = await repo.delete_by_session(
            session_id=self.session_id,
            user_id=self.user_id,
        )
        self.assertEqual(removed, 2)


if __name__ == "__main__":
    unittest.main()
