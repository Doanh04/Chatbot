"""HTTP CRUD, R2 upload, and download endpoints for user-owned knowledge files."""

from __future__ import annotations

import logging
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from chatbot.api.auth import CurrentUser, get_current_user
from chatbot.core.config import get_settings
from chatbot.core.db.session import get_db
from chatbot.core.repositories import KnowledgeFileRepository
from chatbot.schemas.knowledge_file import (
    FileDownloadUrlResponse,
    FileListResponse,
    FileResponse,
    FileUpdateRequest,
)
from chatbot.service.knowledge_file import (
    MAX_UPLOAD_BYTES,
    FileUploadInput,
    FolderNotFoundError,
    clean_filename,
    delete_knowledge_file,
    upload_knowledge_file,
    validate_file_extension,
)
from chatbot.service.storage import ObjectStorage, R2Backend, StorageError
from chatbot.service.vector_store import QdrantVectorStore, VectorStoreError
from chatbot.workers.tasks import index_knowledge_file

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/files", tags=["files"])

_READ_CHUNK = 1024 * 1024


def get_r2_storage() -> ObjectStorage:
    """Provide an ObjectStorage pinned to Cloudflare R2 for file uploads."""
    try:
        return ObjectStorage(R2Backend())
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="R2 storage is not configured",
        ) from exc


def get_storage_for_backend(backend_name: str | None) -> ObjectStorage:
    """Resolve the storage backend recorded on an existing knowledge file."""
    try:
        return ObjectStorage.for_backend(backend_name)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Storage backend '{backend_name}' is not available",
        ) from exc


def get_vector_store() -> QdrantVectorStore:
    return QdrantVectorStore()


def enqueue_index_file(file_id: UUID) -> None:
    """Push a knowledge file indexing job to the Celery Redis queue."""
    index_knowledge_file.delay(str(file_id))


async def _read_limited(upload: UploadFile, limit: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while chunk := await upload.read(_READ_CHUNK):
        total += len(chunk)
        if total > limit:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail=f"File exceeds the {limit} byte limit",
            )
        chunks.append(chunk)
    return b"".join(chunks)


@router.post(
    "/upload",
    response_model=FileResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_file(
    file: UploadFile = File(...),
    folder_id: UUID | None = Form(default=None),
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    storage: ObjectStorage = Depends(get_r2_storage),
) -> FileResponse:
    try:
        filename = clean_filename(file.filename)
        validate_file_extension(filename)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    settings = get_settings()
    content = await _read_limited(file, MAX_UPLOAD_BYTES)
    if not content:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="File is empty",
        )

    try:
        record = await upload_knowledge_file(
            db,
            storage,
            FileUploadInput(
                user_id=current_user.id,
                username=current_user.username,
                project=settings.r2_project_prefix,
                filename=filename,
                content=content,
                content_type=file.content_type,
                folder_id=folder_id,
            ),
        )
    except FolderNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Folder not found",
        ) from exc
    except StorageError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to store file on R2",
        ) from exc

    try:
        enqueue_index_file(record.id)
    except Exception:
        logger.warning(
            "Uploaded file %s to R2, but failed to enqueue Celery indexing task",
            record.id,
            exc_info=True,
        )

    return FileResponse.model_validate(record)


@router.post(
    "/{file_id}/reindex",
    response_model=FileResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def reindex_file(
    file_id: UUID,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> FileResponse:
    repo = KnowledgeFileRepository(db)
    record = await repo.update(
        file_id=file_id,
        user_id=current_user.id,
        changes={"status": "pending", "error": None},
    )
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="File not found",
        )
    await db.commit()

    try:
        enqueue_index_file(record.id)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Failed to enqueue indexing job",
        ) from exc

    return FileResponse.model_validate(record)


@router.get("", response_model=FileListResponse)
async def list_files(
    folder_id: UUID | None = Query(default=None),
    file_status: str | None = Query(default=None, alias="status"),
    search: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> FileListResponse:
    repo = KnowledgeFileRepository(db)
    items = await repo.list_by_user(
        user_id=current_user.id,
        folder_id=folder_id,
        status=file_status,
        search=search,
        limit=limit,
        offset=offset,
    )
    total = await repo.count_by_user(
        user_id=current_user.id,
        folder_id=folder_id,
        status=file_status,
        search=search,
    )
    return FileListResponse(
        items=[FileResponse.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/{file_id}", response_model=FileResponse)
async def get_file(
    file_id: UUID,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> FileResponse:
    repo = KnowledgeFileRepository(db)
    record = await repo.get_by_id(file_id=file_id, user_id=current_user.id)
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="File not found",
        )
    return FileResponse.model_validate(record)


@router.get("/{file_id}/download-url", response_model=FileDownloadUrlResponse)
async def get_file_download_url(
    file_id: UUID,
    expires: int = Query(default=3600, ge=1, le=604800),
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> FileDownloadUrlResponse:
    repo = KnowledgeFileRepository(db)
    record = await repo.get_by_id(file_id=file_id, user_id=current_user.id)
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="File not found",
        )

    storage = get_storage_for_backend(record.storage_backend)
    try:
        url = await storage.presigned_url(record.storage_key, expires=expires)
    except StorageError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to generate download URL",
        ) from exc

    if url is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Storage backend does not support presigned download URLs",
        )
    return FileDownloadUrlResponse(url=url, expires_in=expires)


@router.get("/{file_id}/download")
async def download_file(
    file_id: UUID,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Response:
    repo = KnowledgeFileRepository(db)
    record = await repo.get_by_id(file_id=file_id, user_id=current_user.id)
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="File not found",
        )

    storage = get_storage_for_backend(record.storage_backend)
    try:
        content = await storage.get(record.storage_key)
    except StorageError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to read file from storage",
        ) from exc

    encoded_name = quote(record.name)
    return Response(
        content=content,
        media_type=record.file_type or "application/octet-stream",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{encoded_name}",
        },
    )


@router.patch("/{file_id}", response_model=FileResponse)
async def update_file(
    file_id: UUID,
    request: FileUpdateRequest,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> FileResponse:
    changes = {
        field: getattr(request, field)
        for field in request.model_fields_set
        if field in {"name", "folder_id"}
    }
    if not changes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="At least one field must be provided",
        )

    repo = KnowledgeFileRepository(db)
    try:
        if "name" in changes:
            changes["name"] = clean_filename(changes["name"])
        record = await repo.update(
            file_id=file_id,
            user_id=current_user.id,
            changes=changes,
        )
        if record is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="File not found",
            )
        await db.commit()
    except ValueError as exc:
        await db.rollback()
        detail = str(exc)
        status_code = (
            status.HTTP_404_NOT_FOUND
            if "folder_id does not belong to user" in detail
            else status.HTTP_400_BAD_REQUEST
        )
        raise HTTPException(status_code=status_code, detail=detail) from exc
    except HTTPException:
        await db.rollback()
        raise
    except Exception:
        await db.rollback()
        raise

    if "folder_id" in changes and (record.chunks > 0 or record.status == "ready"):
        store = get_vector_store()
        try:
            await store.update_file_folder(
                user_id=current_user.id,
                file_id=record.id,
                folder_id=record.folder_id,
            )
        except VectorStoreError:
            logger.warning(
                "Updated folder_id in DB for file %s, but Qdrant payload sync failed",
                record.id,
                exc_info=True,
            )
        finally:
            await store.close()

    return FileResponse.model_validate(record)


@router.delete("/{file_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_file(
    file_id: UUID,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Response:
    store = get_vector_store()
    try:
        deleted = await delete_knowledge_file(
            db,
            get_storage_for_backend,
            file_id=file_id,
            user_id=current_user.id,
            vector_store=store,
        )
    except (StorageError, VectorStoreError) as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to delete file from storage or vector store",
        ) from exc
    finally:
        await store.close()

    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="File not found",
        )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
