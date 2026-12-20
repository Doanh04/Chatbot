"""Backend-neutral object storage results (re-exported from schemas.storage)."""

from chatbot.schemas.storage import ObjectHead, StoredObject, UploadedPart


class StorageError(RuntimeError):
    """A storage operation failed."""


__all__ = ["ObjectHead", "StorageError", "StoredObject", "UploadedPart"]
