"""HTTP CRUD and RAG Q&A endpoints for user-owned chat sessions."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from chatbot.api.auth import CurrentUser, get_current_user
from chatbot.core.db.session import get_db
from chatbot.core.repositories import ChatMessageRepository, ChatSessionRepository
from chatbot.schemas.chat_session import (
    AskRequest,
    AskResponse,
    ChatMessageResponse,
    MessageListResponse,
    SessionCreateRequest,
    SessionListResponse,
    SessionResponse,
    SessionUpdateRequest,
)
from chatbot.service.service import (
    RagServiceError,
    SessionNotFoundError,
    ask_in_session,
    prepare_stream_ask_in_session,
)

router = APIRouter(prefix="/sessions", tags=["sessions"])


def _to_session_response(chat_session) -> SessionResponse:
    return SessionResponse(
        id=chat_session.id,
        user_id=chat_session.user_id,
        title=chat_session.title,
        folder_ids=[folder.id for folder in getattr(chat_session, "folders", [])],
        file_ids=[file.id for file in getattr(chat_session, "files", [])],
        created_at=chat_session.created_at,
        updated_at=chat_session.updated_at,
    )


@router.post(
    "",
    response_model=SessionResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_session(
    request: SessionCreateRequest,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> SessionResponse:
    repo = ChatSessionRepository(db)
    try:
        chat_session = await repo.create(
            user_id=current_user.id,
            title=request.title,
            folder_ids=request.folder_ids,
            file_ids=request.file_ids,
        )
        await db.commit()
    except ValueError as exc:
        await db.rollback()
        detail = str(exc)
        status_code = (
            status.HTTP_404_NOT_FOUND
            if "do not belong to user" in detail
            else status.HTTP_400_BAD_REQUEST
        )
        raise HTTPException(status_code=status_code, detail=detail) from exc
    except Exception:
        await db.rollback()
        raise

    return _to_session_response(chat_session)


@router.get("", response_model=SessionListResponse)
async def list_sessions(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    search: str | None = Query(default=None),
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> SessionListResponse:
    repo = ChatSessionRepository(db)
    items = await repo.list_by_user(
        user_id=current_user.id,
        limit=limit,
        offset=offset,
        search=search,
    )
    total = await repo.count_by_user(user_id=current_user.id, search=search)
    return SessionListResponse(
        items=[_to_session_response(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/{session_id}", response_model=SessionResponse)
async def get_session(
    session_id: UUID,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> SessionResponse:
    repo = ChatSessionRepository(db)
    chat_session = await repo.get_by_id(session_id=session_id, user_id=current_user.id)
    if chat_session is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Chat session not found",
        )
    return _to_session_response(chat_session)


@router.patch("/{session_id}", response_model=SessionResponse)
async def update_session(
    session_id: UUID,
    request: SessionUpdateRequest,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> SessionResponse:
    changes = {
        field: getattr(request, field)
        for field in request.model_fields_set
        if field in {"title", "folder_ids", "file_ids"}
    }
    if not changes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="At least one field must be provided",
        )

    repo = ChatSessionRepository(db)
    try:
        chat_session = await repo.update(
            session_id=session_id,
            user_id=current_user.id,
            changes=changes,
        )
        if chat_session is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Chat session not found",
            )
        await db.commit()
    except ValueError as exc:
        await db.rollback()
        detail = str(exc)
        status_code = (
            status.HTTP_404_NOT_FOUND
            if "do not belong to user" in detail
            else status.HTTP_400_BAD_REQUEST
        )
        raise HTTPException(status_code=status_code, detail=detail) from exc
    except HTTPException:
        await db.rollback()
        raise
    except Exception:
        await db.rollback()
        raise

    return _to_session_response(chat_session)


@router.delete("/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_session(
    session_id: UUID,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Response:
    repo = ChatSessionRepository(db)
    try:
        deleted = await repo.delete(session_id=session_id, user_id=current_user.id)
        if not deleted:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Chat session not found",
            )
        await db.commit()
    except HTTPException:
        await db.rollback()
        raise
    except Exception:
        await db.rollback()
        raise

    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{session_id}/messages", response_model=MessageListResponse)
async def list_session_messages(
    session_id: UUID,
    limit: int = Query(default=100, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> MessageListResponse:
    session_repo = ChatSessionRepository(db)
    chat_session = await session_repo.get_by_id(session_id=session_id, user_id=current_user.id)
    if chat_session is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Chat session not found",
        )

    msg_repo = ChatMessageRepository(db)
    items = await msg_repo.list_by_session(
        session_id=session_id,
        user_id=current_user.id,
        limit=limit,
        offset=offset,
    )
    total = await msg_repo.count_by_session(
        session_id=session_id,
        user_id=current_user.id,
    )
    return MessageListResponse(
        items=[ChatMessageResponse.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post("/{session_id}/ask", response_model=AskResponse)
async def ask_session(
    session_id: UUID,
    request: AskRequest,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> AskResponse:
    try:
        return await ask_in_session(
            db,
            user_id=current_user.id,
            session_id=session_id,
            question=request.question,
            top_k=request.top_k,
            reasoning=request.reasoning,
        )
    except SessionNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except RagServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc


@router.post("/{session_id}/ask/stream")
async def ask_session_stream(
    session_id: UUID,
    request: AskRequest,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    try:
        event_stream = await prepare_stream_ask_in_session(
            db,
            user_id=current_user.id,
            session_id=session_id,
            question=request.question,
            top_k=request.top_k,
            reasoning=request.reasoning,
        )
    except SessionNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except RagServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc

    return StreamingResponse(
        event_stream,
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
