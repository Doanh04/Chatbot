"""Business logic for uploading and managing knowledge files on R2."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import PurePosixPath
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from chatbot.core.db.models import KnowledgeFile
from chatbot.core.repositories import KnowledgeFileRepository, KnowledgeFolderRepository
from chatbot.schemas.knowledge_file import FileUploadInput
from chatbot.service.storage import ObjectStorage
from chatbot.service.vector_store import QdrantVectorStore

MAX_UPLOAD_BYTES = 5 * 1024 * 1024  # 5 MiB
ALLOWED_UPLOAD_EXTENSIONS: frozenset[str] = frozenset({
    ".md",
    ".pdf",
    ".txt",
    ".doc",
    ".docx",
})


class FolderNotFoundError(Exception):
    """Raised when the target folder does not exist or does not belong to the user."""


def _safe_segment(value: str, label: str) -> str:
    cleaned = value.strip()
    if (
        not cleaned
        or cleaned in {".", ".."}
        or any(ch in cleaned for ch in "/\\\x00")
    ):
        raise ValueError(f"Invalid {label}")
    return cleaned


def clean_filename(raw_name: str | None) -> str:
    """Extract and validate a safe single filename without directory segments."""
    if not raw_name or "\x00" in raw_name:
        raise ValueError("Invalid filename")
    normalized = raw_name.replace("\\", "/")
    if normalized.endswith("/"):
        raise ValueError("Invalid filename")
    basename = PurePosixPath(normalized).name.strip()
    if not basename or basename in {".", ".."} or len(basename) > 255:
        raise ValueError("Invalid filename")
    return basename


def validate_file_extension(filename: str) -> str:
    """Ensure the uploaded file uses one of the allowed document extensions."""
    suffix = PurePosixPath(filename).suffix.lower()
    if suffix not in ALLOWED_UPLOAD_EXTENSIONS:
        allowed = ", ".join(sorted(ALLOWED_UPLOAD_EXTENSIONS))
        raise ValueError(f"Unsupported file type. Allowed types: {allowed}")
    return suffix


def build_r2_key(
    project: str,
    username: str,
    filename: str,
    *,
    nonce: str | None = None,
) -> str:
    """Build an R2 object key with layout '<project>/<user>/<file>'."""
    safe_project = _safe_segment(project, "project")
    safe_user = _safe_segment(username, "username")
    safe_name = clean_filename(filename)

    token = nonce if nonce is not None else uuid.uuid4().hex[:12]
    safe_token = _safe_segment(token, "nonce")

    path = PurePosixPath(safe_name)
    suffix = path.suffix
    stem = path.stem if suffix else safe_name
    stored_filename = f"{stem}_{safe_token}{suffix}"
    return f"{safe_project}/{safe_user}/{stored_filename}"


async def upload_knowledge_file(
    db: AsyncSession,
    storage: ObjectStorage,
    upload: FileUploadInput,
) -> KnowledgeFile:
    """Validate ownership, upload bytes to R2, and persist pending file metadata."""
    validate_file_extension(upload.filename)
    if upload.folder_id is not None:
        folder = await KnowledgeFolderRepository(db).get_by_id(
            folder_id=upload.folder_id,
            user_id=upload.user_id,
        )
        if folder is None:
            raise FolderNotFoundError("Folder not found")

    key = build_r2_key(upload.project, upload.username, upload.filename)
    stored = await storage.put_at(key, upload.content, upload.content_type)

    repo = KnowledgeFileRepository(db)
    try:
        record = await repo.create(
            user_id=upload.user_id,
            folder_id=upload.folder_id,
            name=upload.filename,
            storage_key=stored.key,
            storage_backend=stored.backend,
            file_type=upload.content_type,
            file_size=stored.size,
            status="pending",
        )
        await db.commit()
    except Exception:
        await db.rollback()
        try:
            await storage.delete(stored.key)
        except Exception:
            pass
        raise

    return record


async def delete_knowledge_file(
    db: AsyncSession,
    storage_for_backend: Callable[[str | None], ObjectStorage],
    *,
    file_id: uuid.UUID,
    user_id: uuid.UUID,
    vector_store: QdrantVectorStore | None = None,
) -> bool:
    """Delete stored object on R2, vectors in Qdrant, then DB record for an owned file."""
    repo = KnowledgeFileRepository(db)
    record = await repo.get_by_id(file_id=file_id, user_id=user_id)
    if record is None:
        return False

    storage = storage_for_backend(record.storage_backend)
    await storage.delete(record.storage_key)

    owns_store = vector_store is None
    store = vector_store or QdrantVectorStore()
    try:
        await store.delete_by_file(user_id=user_id, file_id=file_id)
    finally:
        if owns_store:
            await store.close()

    try:
        await repo.delete(file_id=file_id, user_id=user_id)
        await db.commit()
    except Exception:
        await db.rollback()
        raise

    return True
