"""Unit tests for KnowledgeFolderRepository and /folders CRUD endpoints."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

from fastapi.testclient import TestClient

from chatbot.api.app import app
from chatbot.api.auth import CurrentUser, get_current_user
from chatbot.core.db.session import get_db
from chatbot.core.repositories import KnowledgeFolderRepository
from chatbot.service.knowledge_folder import delete_knowledge_folder


def _folder_record(
    *,
    user_id: uuid.UUID,
    name: str = "Docs",
    description: str | None = "My folder",
    folder_id: uuid.UUID | None = None,
) -> SimpleNamespace:
    now = datetime.now(timezone.utc)
    return SimpleNamespace(
        id=folder_id or uuid.uuid4(),
        user_id=user_id,
        name=name,
        description=description,
        created_at=now,
        updated_at=now,
    )


class KnowledgeFolderRepositoryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.user_id = uuid.uuid4()
        self.folder_id = uuid.uuid4()

    async def test_create_normalizes_name_and_validates(self) -> None:
        db = AsyncMock()
        db.add = MagicMock()
        repo = KnowledgeFolderRepository(db)

        folder = await repo.create(
            user_id=self.user_id,
            name="  Tài liệu  ",
            description="Ghi chú",
        )
        self.assertEqual(folder.name, "Tài liệu")
        self.assertEqual(folder.description, "Ghi chú")
        self.assertEqual(folder.user_id, self.user_id)
        db.add.assert_called_once_with(folder)
        db.flush.assert_awaited_once()

        for bad_name in ("", "   ", "x" * 256):
            with self.assertRaises(ValueError):
                await repo.create(user_id=self.user_id, name=bad_name)

    async def test_exists_by_name_and_count_and_list(self) -> None:
        db = AsyncMock()
        db.scalar.side_effect = [self.folder_id, 2]
        scalar_result = MagicMock()
        scalar_result.all.return_value = [
            _folder_record(user_id=self.user_id, name="Docs"),
        ]
        db.scalars.return_value = scalar_result

        repo = KnowledgeFolderRepository(db)
        self.assertTrue(
            await repo.exists_by_name(
                user_id=self.user_id,
                name="docs",
                exclude_folder_id=uuid.uuid4(),
            )
        )
        self.assertEqual(await repo.count_by_user(user_id=self.user_id, search="doc"), 2)
        items = await repo.list_by_user(
            user_id=self.user_id,
            limit=10,
            offset=0,
            search="doc",
        )
        self.assertEqual(len(items), 1)

        with self.assertRaises(ValueError):
            await repo.list_by_user(user_id=self.user_id, limit=0)
        with self.assertRaises(ValueError):
            await repo.list_by_user(user_id=self.user_id, offset=-1)

    async def test_update_and_delete(self) -> None:
        folder = _folder_record(user_id=self.user_id, folder_id=self.folder_id)
        db = AsyncMock()
        execute_result = MagicMock()
        execute_result.scalar_one_or_none.return_value = folder
        db.execute.return_value = execute_result

        repo = KnowledgeFolderRepository(db)
        updated = await repo.update(
            folder_id=self.folder_id,
            user_id=self.user_id,
            changes={"name": "  Renamed  ", "description": None},
        )
        self.assertIsNotNone(updated)
        self.assertEqual(updated.name, "Renamed")
        self.assertIsNone(updated.description)

        with self.assertRaises(ValueError):
            await repo.update(
                folder_id=self.folder_id,
                user_id=self.user_id,
                changes={"user_id": "invalid"},
            )

        deleted = await repo.delete(folder_id=self.folder_id, user_id=self.user_id)
        self.assertTrue(deleted)
        db.delete.assert_awaited_once_with(folder)

    async def test_delete_folder_service_cleans_r2_qdrant_then_db(self) -> None:
        folder = _folder_record(user_id=self.user_id, folder_id=self.folder_id)
        files = [
            SimpleNamespace(storage_key="chatbot/alice/a.pdf", storage_backend="r2"),
            SimpleNamespace(storage_key="chatbot/alice/b.md", storage_backend="r2"),
        ]
        call_order: list[str] = []

        db = AsyncMock()
        scalar_result = MagicMock()
        scalar_result.all.return_value = files
        db.scalars.return_value = scalar_result
        db.commit.side_effect = lambda: call_order.append("db_commit")

        storage = MagicMock()
        storage.delete = AsyncMock(
            side_effect=lambda key: call_order.append(f"r2_delete:{key}")
        )
        vector_store = MagicMock()
        vector_store.delete_by_folder = AsyncMock(
            side_effect=lambda **_kw: call_order.append("qdrant_delete_folder")
        )

        with patch("chatbot.service.knowledge_folder.KnowledgeFolderRepository") as repo_cls:
            repo_cls.return_value.get_by_id = AsyncMock(return_value=folder)
            repo_cls.return_value.delete = AsyncMock(
                side_effect=lambda **_kw: (call_order.append("db_delete_folder"), True)[1]
            )
            deleted = await delete_knowledge_folder(
                db,
                lambda _backend: storage,
                folder_id=self.folder_id,
                user_id=self.user_id,
                vector_store=vector_store,
            )

        self.assertTrue(deleted)
        self.assertEqual(
            call_order,
            [
                "r2_delete:chatbot/alice/a.pdf",
                "r2_delete:chatbot/alice/b.md",
                "qdrant_delete_folder",
                "db_delete_folder",
                "db_commit",
            ],
        )


class KnowledgeFolderEndpointTests(unittest.TestCase):
    def setUp(self) -> None:
        self.user = CurrentUser(id=uuid.uuid4(), username="alice", roles=("USER",))
        self.db = AsyncMock()
        app.dependency_overrides[get_current_user] = lambda: self.user
        app.dependency_overrides[get_db] = lambda: self.db
        self.addCleanup(app.dependency_overrides.clear)
        self.client = TestClient(app)

    def test_create_folder_success_and_conflict(self) -> None:
        record = _folder_record(user_id=self.user.id, name="Work", description="Projects")
        with patch("chatbot.api.knowledge_folder.KnowledgeFolderRepository") as repo_cls:
            repo_cls.return_value.exists_by_name = AsyncMock(return_value=False)
            repo_cls.return_value.create = AsyncMock(return_value=record)

            response = self.client.post(
                "/folders",
                json={"name": "Work", "description": "Projects"},
            )

        self.assertEqual(response.status_code, 201, response.text)
        body = response.json()
        self.assertEqual(body["id"], str(record.id))
        self.assertEqual(body["name"], "Work")
        self.db.commit.assert_awaited_once()

        self.db.reset_mock()
        with patch("chatbot.api.knowledge_folder.KnowledgeFolderRepository") as repo_cls:
            repo_cls.return_value.exists_by_name = AsyncMock(return_value=True)
            response = self.client.post("/folders", json={"name": "Work"})
        self.assertEqual(response.status_code, 409)
        self.db.rollback.assert_awaited_once()

    def test_list_and_get_folder(self) -> None:
        record = _folder_record(user_id=self.user.id, name="Notes")
        with patch("chatbot.api.knowledge_folder.KnowledgeFolderRepository") as repo_cls:
            repo_cls.return_value.list_by_user = AsyncMock(return_value=[record])
            repo_cls.return_value.count_by_user = AsyncMock(return_value=1)
            response = self.client.get("/folders?limit=20&offset=0&search=Not")

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["total"], 1)
        self.assertEqual(len(body["items"]), 1)
        self.assertEqual(body["items"][0]["name"], "Notes")

        with patch("chatbot.api.knowledge_folder.KnowledgeFolderRepository") as repo_cls:
            repo_cls.return_value.get_by_id = AsyncMock(return_value=record)
            response = self.client.get(f"/folders/{record.id}")
        self.assertEqual(response.status_code, 200)

        with patch("chatbot.api.knowledge_folder.KnowledgeFolderRepository") as repo_cls:
            repo_cls.return_value.get_by_id = AsyncMock(return_value=None)
            response = self.client.get(f"/folders/{uuid.uuid4()}")
        self.assertEqual(response.status_code, 404)

    def test_update_folder_success_validation_and_not_found(self) -> None:
        record = _folder_record(user_id=self.user.id, name="Updated", description=None)
        with patch("chatbot.api.knowledge_folder.KnowledgeFolderRepository") as repo_cls:
            repo_cls.return_value.exists_by_name = AsyncMock(return_value=False)
            repo_cls.return_value.update = AsyncMock(return_value=record)
            response = self.client.patch(
                f"/folders/{record.id}",
                json={"name": "Updated", "description": None},
            )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["name"], "Updated")
        self.assertIsNone(response.json()["description"])
        self.db.commit.assert_awaited_once()

        response = self.client.patch(f"/folders/{record.id}", json={})
        self.assertEqual(response.status_code, 400)

        with patch("chatbot.api.knowledge_folder.KnowledgeFolderRepository") as repo_cls:
            repo_cls.return_value.exists_by_name = AsyncMock(return_value=False)
            repo_cls.return_value.update = AsyncMock(return_value=None)
            response = self.client.patch(f"/folders/{uuid.uuid4()}", json={"name": "Missing"})
        self.assertEqual(response.status_code, 404)

    def test_delete_folder_and_requires_auth(self) -> None:
        folder_id = uuid.uuid4()
        fake_store = MagicMock()
        fake_store.close = AsyncMock()
        with (
            patch(
                "chatbot.api.knowledge_folder.delete_knowledge_folder",
                AsyncMock(return_value=True),
            ),
            patch("chatbot.api.knowledge_folder.get_vector_store", return_value=fake_store),
        ):
            response = self.client.delete(f"/folders/{folder_id}")
        self.assertEqual(response.status_code, 204)

        with (
            patch(
                "chatbot.api.knowledge_folder.delete_knowledge_folder",
                AsyncMock(return_value=False),
            ),
            patch("chatbot.api.knowledge_folder.get_vector_store", return_value=fake_store),
        ):
            response = self.client.delete(f"/folders/{uuid.uuid4()}")
        self.assertEqual(response.status_code, 404)

        app.dependency_overrides.pop(get_current_user)
        response = self.client.get("/folders")
        self.assertEqual(response.status_code, 401)


if __name__ == "__main__":
    unittest.main()
