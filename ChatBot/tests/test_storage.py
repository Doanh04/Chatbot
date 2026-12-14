"""Focused checks for the storage façade and the R2 API mapping."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from chatbot.service.storage import LocalBackend, ObjectStorage, R2Backend, StorageError


class LocalStorageTests(unittest.IsolatedAsyncioTestCase):
    async def test_roundtrip_and_key_safety(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            storage = ObjectStorage(LocalBackend(directory))
            obj = await storage.put("chatdoc", 42, "notes.pdf", b"hello", "application/pdf")
            self.assertEqual(obj.backend, "local")
            self.assertEqual(obj.size, 5)
            self.assertTrue(await storage.exists(obj.key))
            self.assertEqual(await storage.get(obj.key), b"hello")
            self.assertEqual((await storage.head(obj.key)).size, 5)
            self.assertIsNone(await storage.presigned_url(obj.key))
            await storage.delete(obj.key)
            self.assertFalse(await storage.exists(obj.key))
            with self.assertRaises(StorageError):
                await storage.get(obj.key)
            with self.assertRaises(ValueError):
                await storage.put_at("../outside", b"unsafe")
            with self.assertRaises(ValueError):
                storage.build_key("chatdoc", 42, "../outside")
            self.assertFalse((Path(directory).parent / "outside").exists())


class R2BackendTests(unittest.TestCase):
    @patch("chatbot.service.storage.backends.get_settings")
    @patch("chatbot.service.storage.backends.is_configured", return_value=True)
    @patch("chatbot.service.storage.backends.get_r2_client")
    def test_client_calls_and_multipart(self, get_client, _configured, get_settings) -> None:
        get_settings.return_value = SimpleNamespace(r2_bucket="toolbot")
        client = MagicMock()
        get_client.return_value = client
        client.get_object.return_value = {"Body": MagicMock(read=MagicMock(return_value=b"data"))}
        client.head_object.return_value = {"ContentLength": 4, "ContentType": "text/plain"}
        client.create_multipart_upload.return_value = {"UploadId": "upload-1"}
        client.list_parts.return_value = {
            "Parts": [{"PartNumber": 1, "Size": 4, "ETag": '"abc"'}],
            "IsTruncated": False,
        }
        client.generate_presigned_url.return_value = "https://example.test/signed"
        backend = R2Backend()
        backend.put("chatdoc/42/a.txt", b"data", "text/plain")
        client.put_object.assert_called_once_with(
            Bucket="toolbot", Key="chatdoc/42/a.txt", Body=b"data", ContentType="text/plain"
        )
        self.assertEqual(backend.get("chatdoc/42/a.txt"), b"data")
        self.assertEqual(backend.head("chatdoc/42/a.txt").size, 4)
        self.assertEqual(backend.create_multipart_upload("chatdoc/42/a.txt", None), "upload-1")
        self.assertEqual(backend.list_parts("chatdoc/42/a.txt", "upload-1")[0].etag, "abc")
        backend.complete_multipart_upload(
            "chatdoc/42/a.txt", "upload-1", [(2, '"two"'), (1, '"one"')]
        )
        self.assertEqual(
            client.complete_multipart_upload.call_args.kwargs["MultipartUpload"]["Parts"],
            [{"PartNumber": 1, "ETag": "one"}, {"PartNumber": 2, "ETag": "two"}],
        )
        self.assertEqual(
            backend.presigned_put_url("chatdoc/42/a.txt", "text/plain", 300),
            "https://example.test/signed",
        )
        self.assertEqual(
            client.generate_presigned_url.call_args.kwargs["Params"]["ContentType"],
            "text/plain",
        )
        with self.assertRaises(ValueError):
            backend.presigned_url("chatdoc/42/a.txt", 604801)


if __name__ == "__main__":
    unittest.main()
