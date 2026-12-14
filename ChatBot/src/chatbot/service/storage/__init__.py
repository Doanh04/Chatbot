"""Shared object storage infrastructure, independent of database metadata."""

from chatbot.service.storage.backends import (
    LocalBackend,
    R2Backend,
    backend_for_name,
    default_backend,
    is_configured,
)
from chatbot.service.storage.base import StorageBackend
from chatbot.service.storage.models import ObjectHead, StorageError, StoredObject, UploadedPart
from chatbot.service.storage.service import ObjectStorage, build_storage

__all__ = [
    "ObjectStorage",
    "build_storage",
    "StorageBackend",
    "R2Backend",
    "LocalBackend",
    "default_backend",
    "backend_for_name",
    "StoredObject",
    "ObjectHead",
    "UploadedPart",
    "StorageError",
    "is_configured",
]
