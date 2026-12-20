"""Pydantic schemas for the ChatBot API and services."""

from chatbot.schemas.auth import CurrentUser, TokenClaims
from chatbot.schemas.chat_session import (
    AskRequest,
    AskResponse,
    ChatMessageResponse,
    MessageListResponse,
    MessageSource,
    SessionCreateRequest,
    SessionListResponse,
    SessionResponse,
    SessionUpdateRequest,
)
from chatbot.schemas.chunking import ChunkingConfig, TextChunk, TextSection
from chatbot.schemas.indexing import IndexingResult
from chatbot.schemas.knowledge_file import (
    FileDownloadUrlResponse,
    FileListResponse,
    FileResponse,
    FileUpdateRequest,
    FileUploadInput,
)
from chatbot.schemas.knowledge_folder import (
    FolderCreateRequest,
    FolderListResponse,
    FolderResponse,
    FolderUpdateRequest,
)
from chatbot.schemas.parser import ParsedDocument
from chatbot.schemas.storage import ObjectHead, StoredObject, UploadedPart
from chatbot.schemas.vector_store import ChunkVectorRecord, VectorSearchHit

__all__ = [
    "AskRequest",
    "AskResponse",
    "ChatMessageResponse",
    "ChunkVectorRecord",
    "ChunkingConfig",
    "CurrentUser",
    "FileDownloadUrlResponse",
    "FileListResponse",
    "FileResponse",
    "FileUpdateRequest",
    "FileUploadInput",
    "FolderCreateRequest",
    "FolderListResponse",
    "FolderResponse",
    "FolderUpdateRequest",
    "IndexingResult",
    "MessageListResponse",
    "MessageSource",
    "ObjectHead",
    "ParsedDocument",
    "SessionCreateRequest",
    "SessionListResponse",
    "SessionResponse",
    "SessionUpdateRequest",
    "StoredObject",
    "TextChunk",
    "TextSection",
    "TokenClaims",
    "UploadedPart",
    "VectorSearchHit",
]
