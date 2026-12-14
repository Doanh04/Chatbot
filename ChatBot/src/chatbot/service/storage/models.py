"""Backend-neutral object storage results."""

from dataclasses import dataclass


@dataclass(frozen=True)
class StoredObject:
    key: str
    backend: str
    size: int
    content_type: str | None = None


@dataclass(frozen=True)
class ObjectHead:
    size: int
    content_type: str | None = None


@dataclass(frozen=True)
class UploadedPart:
    part_number: int
    size: int
    etag: str


class StorageError(RuntimeError):
    """A storage operation failed."""
