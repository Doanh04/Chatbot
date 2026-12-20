"""Async, database-independent façade for object storage."""

from __future__ import annotations

import asyncio
import uuid

from chatbot.service.storage.backends import backend_for_name, default_backend
from chatbot.service.storage.base import StorageBackend
from chatbot.service.storage.models import ObjectHead, StoredObject, UploadedPart

# Kiểm tra xem một thành phần của key lưu trữ có hợp lệ hay không. Nếu không hợp lệ, ném ra ValueError.
def _key_component(value: str | int) -> str:
    component = str(value)
    if not component or component in {".", ".."} or any(c in component for c in "/\\\x00"):
        raise ValueError("Invalid storage key component")
    return component


class ObjectStorage:
    """Store and retrieve bytes through the configured backend."""

    def __init__(self, backend: StorageBackend | None = None) -> None:
        self._backend = backend if backend is not None else default_backend()

    @classmethod
    def for_backend(cls, name: str | None) -> ObjectStorage:
        """Read an existing object from the backend saved with its metadata."""
        return cls(backend_for_name(name)) if name is not None else cls()

    @property
    def backend_name(self) -> str:
        return self._backend.name

    @property
    def supports_direct_upload(self) -> bool:
        return self._backend.supports_direct_upload

    @staticmethod
    def build_key(
        namespace: str, user_id: int | str, original_name: str, subdir: str | None = None
    ) -> str:
        parts = [_key_component(namespace), _key_component(user_id)]
        if subdir is not None:
            parts.append(_key_component(subdir))
        parts.extend((str(uuid.uuid4()), _key_component(original_name)))
        return "/".join(parts)

    async def put(
        self,
        namespace: str,
        user_id: int | str,
        original_name: str,
        content: bytes,
        content_type: str | None = None,
        subdir: str | None = None,
    ) -> StoredObject:
        key = self.build_key(namespace, user_id, original_name, subdir)
        return await self.put_at(key, content, content_type)

    async def put_at(
        self, key: str, content: bytes, content_type: str | None = None
    ) -> StoredObject:
        await asyncio.to_thread(self._backend.put, key, content, content_type)
        return StoredObject(
            key=key,
            backend=self.backend_name,
            size=len(content),
            content_type=content_type,
        )

    async def get(self, key: str) -> bytes:
        return await asyncio.to_thread(self._backend.get, key)

    async def delete(self, key: str) -> None:
        await asyncio.to_thread(self._backend.delete, key)

    async def exists(self, key: str) -> bool:
        return await asyncio.to_thread(self._backend.exists, key)

    async def presigned_url(self, key: str, expires: int = 3600) -> str | None:
        return await asyncio.to_thread(self._backend.presigned_url, key, expires)

    async def head(self, key: str) -> ObjectHead | None:
        return await asyncio.to_thread(self._backend.head, key)

    async def presigned_put_url(
        self, key: str, content_type: str | None, expires: int
    ) -> str | None:
        return await asyncio.to_thread(self._backend.presigned_put_url, key, content_type, expires)

    async def create_multipart_upload(self, key: str, content_type: str | None) -> str | None:
        return await asyncio.to_thread(self._backend.create_multipart_upload, key, content_type)

    async def presign_upload_parts(
        self, key: str, upload_id: str, part_numbers: list[int], expires: int
    ) -> dict[int, str]:
        return await asyncio.to_thread(
            self._backend.presign_upload_parts, key, upload_id, part_numbers, expires
        )

    async def list_parts(self, key: str, upload_id: str) -> list[UploadedPart]:
        return await asyncio.to_thread(self._backend.list_parts, key, upload_id)

    async def complete_multipart_upload(
        self, key: str, upload_id: str, parts: list[tuple[int, str]]
    ) -> None:
        await asyncio.to_thread(self._backend.complete_multipart_upload, key, upload_id, parts)

    async def abort_multipart_upload(self, key: str, upload_id: str) -> None:
        await asyncio.to_thread(self._backend.abort_multipart_upload, key, upload_id)


def build_storage(backend: StorageBackend | None = None) -> ObjectStorage:
    return ObjectStorage(backend)
