"""Synchronous interface implemented by each storage backend."""

from abc import ABC, abstractmethod

from chatbot.service.storage.models import ObjectHead, StorageError, UploadedPart


class StorageBackend(ABC):
    name: str
    supports_direct_upload = False

    @abstractmethod
    def put(self, key: str, content: bytes, content_type: str | None = None) -> None: ...

    @abstractmethod
    def get(self, key: str) -> bytes: ...

    @abstractmethod
    def delete(self, key: str) -> None: ...

    @abstractmethod
    def exists(self, key: str) -> bool: ...

    def presigned_url(self, key: str, expires: int = 3600) -> str | None:
        return None

    def head(self, key: str) -> ObjectHead | None:
        return None

    def presigned_put_url(self, key: str, content_type: str | None, expires: int) -> str | None:
        return None

    def create_multipart_upload(self, key: str, content_type: str | None) -> str | None:
        return None

    def presign_upload_parts(
        self, key: str, upload_id: str, part_numbers: list[int], expires: int
    ) -> dict[int, str]:
        return {}

    def list_parts(self, key: str, upload_id: str) -> list[UploadedPart]:
        return []

    def complete_multipart_upload(
        self, key: str, upload_id: str, parts: list[tuple[int, str]]
    ) -> None:
        raise StorageError("Multipart upload is not supported by this backend")

    def abort_multipart_upload(self, key: str, upload_id: str) -> None:
        return None
