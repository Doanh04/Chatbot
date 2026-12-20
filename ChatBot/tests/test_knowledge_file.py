"""Unit tests for R2 knowledge file service and full /files CRUD endpoints."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

from fastapi.testclient import TestClient

from chatbot.api.app import app
from chatbot.api.auth import CurrentUser, get_current_user
from chatbot.api.knowledge_file import get_r2_storage
from chatbot.core.db.session import get_db
from chatbot.service.knowledge_file import (
    FileUploadInput,
    FolderNotFoundError,
    build_r2_key,
    clean_filename,
    delete_knowledge_file,
    upload_knowledge_file,
    validate_file_extension,
)
from chatbot.service.storage import StorageError, StoredObject


def _file_record(
    *,
    user_id: uuid.UUID,
    name: str = "report.pdf",
    folder_id: uuid.UUID | None = None,
    file_id: uuid.UUID | None = None,
    storage_key: str = "chatbot/alice/report_abc123def456.pdf",
    storage_backend: str = "r2",
    file_type: str | None = "application/pdf",
    file_size: int | None = 12,
    status: str = "pending",
) -> SimpleNamespace:
    now = datetime.now(timezone.utc)
    return SimpleNamespace(
        id=file_id or uuid.uuid4(),
        user_id=user_id,
        folder_id=folder_id,
        name=name,
        storage_key=storage_key,
        storage_backend=storage_backend,
        file_type=file_type,
        file_size=file_size,
        status=status,
        chunks=0,
        error=None,
        created_at=now,
        updated_at=now,
    )


class R2KeyAndFilenameTests(unittest.TestCase):
    def test_build_r2_key_uses_project_user_file_layout(self) -> None:
        key = build_r2_key("chatbot", "alice", "Báo cáo.pdf", nonce="abc123")
        parts = key.split("/")
        self.assertEqual(len(parts), 3)
        self.assertEqual(parts, ["chatbot", "alice", "Báo cáo_abc123.pdf"])

        key_no_ext = build_r2_key("chatbot", "alice", "README", nonce="xyz789")
        self.assertEqual(key_no_ext, "chatbot/alice/README_xyz789")

        self.assertNotEqual(
            build_r2_key("chatbot", "alice", "a.pdf"),
            build_r2_key("chatbot", "alice", "a.pdf"),
        )

    def test_clean_filename_and_reject_unsafe_segments(self) -> None:
        self.assertEqual(clean_filename("C:\\tmp\\notes.txt"), "notes.txt")
        self.assertEqual(clean_filename("../../etc/passwd"), "passwd")
        for bad in (None, "", "   ", ".", "..", "dir/", "a\x00b", "x" * 256):
            with self.assertRaises(ValueError):
                clean_filename(bad)
        with self.assertRaises(ValueError):
            build_r2_key("../bad", "alice", "a.pdf")
        with self.assertRaises(ValueError):
            build_r2_key("chatbot", "alice/bob", "a.pdf")

    def test_validate_file_extension_allows_only_supported_documents(self) -> None:
        for allowed in ("notes.md", "DOC.MD", "report.pdf", "readme.txt", "old.doc", "spec.docx"):
            self.assertTrue(validate_file_extension(allowed).startswith("."))
        for rejected in ("photo.png", "archive.zip", "script.exe", "sheet.csv", "no_extension"):
            with self.assertRaises(ValueError):
                validate_file_extension(rejected)


class KnowledgeFileServiceTests(unittest.IsolatedAsyncioTestCase):
    def _upload_input(self, folder_id: uuid.UUID | None = None) -> FileUploadInput:
        return FileUploadInput(
            user_id=uuid.uuid4(),
            username="alice",
            project="chatbot",
            filename="report.pdf",
            content=b"hello-world!",
            content_type="application/pdf",
            folder_id=folder_id,
        )

    async def test_upload_stores_on_r2_and_commits_record(self) -> None:
        db = AsyncMock()
        storage = MagicMock()
        storage.put_at = AsyncMock(
            side_effect=lambda k, c, t: StoredObject(
                key=k, backend="r2", size=len(c), content_type=t
            )
        )
        with patch("chatbot.service.knowledge_file.KnowledgeFileRepository") as repo_cls:
            repo_cls.return_value.create = AsyncMock(return_value="saved-record")
            result = await upload_knowledge_file(db, storage, self._upload_input())

        self.assertEqual(result, "saved-record")
        kwargs = repo_cls.return_value.create.await_args.kwargs
        self.assertEqual(kwargs["storage_backend"], "r2")
        self.assertEqual(kwargs["status"], "pending")
        self.assertEqual(kwargs["file_size"], 12)
        parts = kwargs["storage_key"].split("/")
        self.assertEqual(len(parts), 3)
        self.assertEqual(parts[:2], ["chatbot", "alice"])
        self.assertTrue(parts[2].startswith("report_") and parts[2].endswith(".pdf"))
        db.commit.assert_awaited_once()

    async def test_upload_rolls_back_and_deletes_r2_object_on_db_error(self) -> None:
        db = AsyncMock()
        storage = MagicMock()
        storage.put_at = AsyncMock(
            side_effect=lambda k, c, t: StoredObject(
                key=k, backend="r2", size=len(c), content_type=t
            )
        )
        storage.delete = AsyncMock()
        with patch("chatbot.service.knowledge_file.KnowledgeFileRepository") as repo_cls:
            repo_cls.return_value.create = AsyncMock(side_effect=RuntimeError("db down"))
            with self.assertRaises(RuntimeError):
                await upload_knowledge_file(db, storage, self._upload_input())

        db.rollback.assert_awaited_once()
        storage.delete.assert_awaited_once()

    async def test_upload_rejects_foreign_folder_before_r2_put(self) -> None:
        storage = MagicMock()
        storage.put_at = AsyncMock()
        with patch("chatbot.service.knowledge_file.KnowledgeFolderRepository") as folder_repo:
            folder_repo.return_value.get_by_id = AsyncMock(return_value=None)
            with self.assertRaises(FolderNotFoundError):
                await upload_knowledge_file(
                    AsyncMock(), storage, self._upload_input(folder_id=uuid.uuid4())
                )
        storage.put_at.assert_not_awaited()

    async def test_delete_removes_r2_object_and_db_record(self) -> None:
        user_id = uuid.uuid4()
        record = _file_record(user_id=user_id, status="pending")
        call_order: list[str] = []

        db = AsyncMock()
        db.commit.side_effect = lambda: call_order.append("db_commit")
        storage = MagicMock()
        storage.delete = AsyncMock(side_effect=lambda _key: call_order.append("r2_delete"))
        vector_store = MagicMock()
        vector_store.delete_by_file = AsyncMock(
            side_effect=lambda **_kw: call_order.append("qdrant_delete")
        )
        with patch("chatbot.service.knowledge_file.KnowledgeFileRepository") as repo_cls:
            repo_cls.return_value.get_by_id = AsyncMock(return_value=record)
            repo_cls.return_value.delete = AsyncMock(
                side_effect=lambda **_kw: (call_order.append("db_delete"), True)[1]
            )
            deleted = await delete_knowledge_file(
                db,
                lambda _name: storage,
                file_id=record.id,
                user_id=user_id,
                vector_store=vector_store,
            )

        self.assertTrue(deleted)
        self.assertEqual(
            call_order,
            ["r2_delete", "qdrant_delete", "db_delete", "db_commit"],
        )
        storage.delete.assert_awaited_once_with(record.storage_key)
        vector_store.delete_by_file.assert_awaited_once_with(
            user_id=user_id, file_id=record.id
        )
        repo_cls.return_value.delete.assert_awaited_once_with(
            file_id=record.id, user_id=user_id
        )
        db.commit.assert_awaited_once()


class KnowledgeFileEndpointTests(unittest.TestCase):
    def setUp(self) -> None:
        self.user = CurrentUser(id=uuid.uuid4(), username="alice", roles=("USER",))
        self.db = AsyncMock()
        self.storage = MagicMock()
        app.dependency_overrides[get_current_user] = lambda: self.user
        app.dependency_overrides[get_db] = lambda: self.db
        app.dependency_overrides[get_r2_storage] = lambda: self.storage
        self.addCleanup(app.dependency_overrides.clear)
        self.client = TestClient(app)

    def test_upload_endpoint_success_and_error_cases(self) -> None:
        record = _file_record(user_id=self.user.id, name="notes.pdf")
        with (
            patch(
                "chatbot.api.knowledge_file.get_settings",
                return_value=SimpleNamespace(r2_project_prefix="chatbot"),
            ),
            patch(
                "chatbot.api.knowledge_file.upload_knowledge_file",
                AsyncMock(return_value=record),
            ) as mock_upload,
            patch("chatbot.api.knowledge_file.enqueue_index_file") as mock_enqueue,
        ):
            response = self.client.post(
                "/files/upload",
                files={"file": ("notes.pdf", b"pdf-content", "application/pdf")},
            )

        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(response.json()["storage_backend"], "r2")
        mock_enqueue.assert_called_once_with(record.id)
        sent = mock_upload.await_args.args[2]
        self.assertEqual(
            (sent.project, sent.username, sent.filename, sent.content),
            ("chatbot", "alice", "notes.pdf", b"pdf-content"),
        )

        response = self.client.post(
            "/files/upload", files={"file": ("empty.txt", b"", "text/plain")}
        )
        self.assertEqual(response.status_code, 400)

        response = self.client.post(
            "/files/upload", files={"file": ("image.png", b"png-bytes", "image/png")}
        )
        self.assertEqual(response.status_code, 400)

        with patch("chatbot.api.knowledge_file.MAX_UPLOAD_BYTES", 3):
            response = self.client.post(
                "/files/upload", files={"file": ("big.txt", b"1234", "text/plain")}
            )
        self.assertEqual(response.status_code, 413)

        with patch(
            "chatbot.api.knowledge_file.upload_knowledge_file",
            AsyncMock(side_effect=FolderNotFoundError()),
        ):
            response = self.client.post(
                "/files/upload", files={"file": ("a.txt", b"data", "text/plain")}
            )
        self.assertEqual(response.status_code, 404)

        with patch(
            "chatbot.api.knowledge_file.upload_knowledge_file",
            AsyncMock(side_effect=StorageError("r2 error")),
        ):
            response = self.client.post(
                "/files/upload", files={"file": ("a.txt", b"data", "text/plain")}
            )
        self.assertEqual(response.status_code, 502)

    def test_list_get_download_and_presigned_url(self) -> None:
        record = _file_record(user_id=self.user.id, name="guide.pdf")
        with patch("chatbot.api.knowledge_file.KnowledgeFileRepository") as repo_cls:
            repo_cls.return_value.list_by_user = AsyncMock(return_value=[record])
            repo_cls.return_value.count_by_user = AsyncMock(return_value=1)
            response = self.client.get("/files?limit=10&offset=0&search=guide")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["total"], 1)
        self.assertEqual(response.json()["items"][0]["name"], "guide.pdf")

        with patch("chatbot.api.knowledge_file.KnowledgeFileRepository") as repo_cls:
            repo_cls.return_value.get_by_id = AsyncMock(return_value=record)
            response = self.client.get(f"/files/{record.id}")
        self.assertEqual(response.status_code, 200)

        fake_storage = MagicMock()
        fake_storage.presigned_url = AsyncMock(return_value="https://r2.example/signed")
        fake_storage.get = AsyncMock(return_value=b"file-bytes")
        with (
            patch("chatbot.api.knowledge_file.KnowledgeFileRepository") as repo_cls,
            patch(
                "chatbot.api.knowledge_file.get_storage_for_backend",
                return_value=fake_storage,
            ),
        ):
            repo_cls.return_value.get_by_id = AsyncMock(return_value=record)
            url_resp = self.client.get(f"/files/{record.id}/download-url?expires=600")
            dl_resp = self.client.get(f"/files/{record.id}/download")

        self.assertEqual(url_resp.status_code, 200, url_resp.text)
        self.assertEqual(
            url_resp.json(),
            {"url": "https://r2.example/signed", "expires_in": 600},
        )
        self.assertEqual(dl_resp.status_code, 200)
        self.assertEqual(dl_resp.content, b"file-bytes")
        self.assertIn("attachment", dl_resp.headers["content-disposition"])

    def test_update_delete_and_requires_auth(self) -> None:
        record = _file_record(
            user_id=self.user.id, name="renamed.pdf", folder_id=None, status="ready"
        )
        record.chunks = 2
        fake_store = MagicMock()
        fake_store.update_file_folder = AsyncMock()
        fake_store.close = AsyncMock()
        with (
            patch("chatbot.api.knowledge_file.KnowledgeFileRepository") as repo_cls,
            patch("chatbot.api.knowledge_file.get_vector_store", return_value=fake_store),
        ):
            repo_cls.return_value.update = AsyncMock(return_value=record)
            response = self.client.patch(
                f"/files/{record.id}",
                json={"name": "renamed.pdf", "folder_id": None},
            )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["name"], "renamed.pdf")
        self.db.commit.assert_awaited_once()
        fake_store.update_file_folder.assert_awaited_once_with(
            user_id=self.user.id,
            file_id=record.id,
            folder_id=None,
        )

        with (
            patch("chatbot.api.knowledge_file.KnowledgeFileRepository") as repo_cls,
            patch("chatbot.api.knowledge_file.enqueue_index_file") as mock_enqueue,
        ):
            repo_cls.return_value.update = AsyncMock(return_value=record)
            reindex_resp = self.client.post(f"/files/{record.id}/reindex")
        self.assertEqual(reindex_resp.status_code, 202, reindex_resp.text)
        mock_enqueue.assert_called_once_with(record.id)

        response = self.client.patch(f"/files/{record.id}", json={})
        self.assertEqual(response.status_code, 400)

        with (
            patch(
                "chatbot.api.knowledge_file.delete_knowledge_file",
                AsyncMock(return_value=True),
            ),
            patch("chatbot.api.knowledge_file.get_vector_store", return_value=fake_store),
        ):
            response = self.client.delete(f"/files/{record.id}")
        self.assertEqual(response.status_code, 204)

        with (
            patch(
                "chatbot.api.knowledge_file.delete_knowledge_file",
                AsyncMock(return_value=False),
            ),
            patch("chatbot.api.knowledge_file.get_vector_store", return_value=fake_store),
        ):
            response = self.client.delete(f"/files/{uuid.uuid4()}")
        self.assertEqual(response.status_code, 404)

        app.dependency_overrides.pop(get_current_user)
        response = self.client.get("/files")
        self.assertEqual(response.status_code, 401)


if __name__ == "__main__":
    unittest.main()
