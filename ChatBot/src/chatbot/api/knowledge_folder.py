"""HTTP CRUD endpoints for user-owned knowledge folders."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from chatbot.api.auth import CurrentUser, get_current_user
from chatbot.api.knowledge_file import get_storage_for_backend, get_vector_store
from chatbot.core.db.session import get_db
from chatbot.core.repositories import KnowledgeFolderRepository
from chatbot.schemas.knowledge_folder import (
    FolderCreateRequest,
    FolderListResponse,
    FolderResponse,
    FolderUpdateRequest,
)
from chatbot.service.knowledge_folder import delete_knowledge_folder
from chatbot.service.storage import StorageError
from chatbot.service.vector_store import VectorStoreError

router = APIRouter(prefix="/folders", tags=["folders"])


@router.post(
    "",
    response_model=FolderResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_folder(
    request: FolderCreateRequest,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> FolderResponse:
    repo = KnowledgeFolderRepository(db)
    try:
        if await repo.exists_by_name(user_id=current_user.id, name=request.name):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Folder name already exists",
            )
        folder = await repo.create(
            user_id=current_user.id,
            name=request.name,
            description=request.description,
        )
        await db.commit()
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except HTTPException:
        await db.rollback()
        raise
    except Exception:
        await db.rollback()
        raise

    return FolderResponse.model_validate(folder)


@router.get("", response_model=FolderListResponse)
async def list_folders(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    search: str | None = Query(default=None),
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> FolderListResponse:
    repo = KnowledgeFolderRepository(db)
    items = await repo.list_by_user(
        user_id=current_user.id,
        limit=limit,
        offset=offset,
        search=search,
    )
    total = await repo.count_by_user(user_id=current_user.id, search=search)
    return FolderListResponse(
        items=[FolderResponse.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/{folder_id}", response_model=FolderResponse)
async def get_folder(
    folder_id: UUID,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> FolderResponse:
    repo = KnowledgeFolderRepository(db)
    folder = await repo.get_by_id(folder_id=folder_id, user_id=current_user.id)
    if folder is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Folder not found",
        )
    return FolderResponse.model_validate(folder)


@router.patch("/{folder_id}", response_model=FolderResponse)
async def update_folder(
    folder_id: UUID,
    request: FolderUpdateRequest,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> FolderResponse:
    changes = {
        field: getattr(request, field)
        for field in request.model_fields_set
        if field in {"name", "description"}
    }
    if not changes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="At least one field must be provided",
        )

    repo = KnowledgeFolderRepository(db)
    try:
        if "name" in changes:
            if changes["name"] is None or not changes["name"].strip():
                raise ValueError("name must contain 1 to 255 characters")
            if await repo.exists_by_name(
                user_id=current_user.id,
                name=changes["name"],
                exclude_folder_id=folder_id,
            ):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Folder name already exists",
                )

        folder = await repo.update(
            folder_id=folder_id,
            user_id=current_user.id,
            changes=changes,
        )
        if folder is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Folder not found",
            )
        await db.commit()
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except HTTPException:
        await db.rollback()
        raise
    except Exception:
        await db.rollback()
        raise

    return FolderResponse.model_validate(folder)


@router.delete("/{folder_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_folder(
    folder_id: UUID,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Response:
    store = get_vector_store()
    try:
        deleted = await delete_knowledge_folder(
            db,
            get_storage_for_backend,
            folder_id=folder_id,
            user_id=current_user.id,
            vector_store=store,
        )
    except (StorageError, VectorStoreError) as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to delete folder files from storage or vector store",
        ) from exc
    finally:
        await store.close()

    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Folder not found",
        )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
