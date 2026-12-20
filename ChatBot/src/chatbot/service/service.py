"""Core ChatBot orchestration services: summarization, indexing, and RAG Q&A."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
import json
import logging
from typing import Any
from uuid import UUID

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from chatbot.core.config import get_chat_llm, get_settings
from chatbot.core.db.models import KnowledgeFile
from chatbot.core.repositories import ChatMessageRepository, ChatSessionRepository
from chatbot.schemas.chat_session import AskResponse, MessageSource
from chatbot.schemas.indexing import IndexingResult
from chatbot.schemas.vector_store import ChunkVectorRecord
from chatbot.service.chunking import chunk_text
from chatbot.service.embedding import EmbeddingError, EmbeddingService
from chatbot.service.parser import DocumentParseError, parse_document
from chatbot.service.prompt import (
    RAG_QA_SYSTEM_PROMPT,
    REWRITE_SYSTEM_PROMPT,
    SUMMARY_SYSTEM_PROMPT,
    build_rag_qa_user_prompt,
    build_rewrite_user_prompt,
    build_summary_user_prompt,
)
from chatbot.service.storage import ObjectStorage
from chatbot.service.vector_store import QdrantVectorStore, VectorStoreError

logger = logging.getLogger(__name__)

_MAX_ERROR_LENGTH = 1000
HISTORY_WINDOW = 10
MAX_SUMMARY_FILES = 20
MAX_SNIPPET_CHARS = 300
AUTO_TITLE_MAX_CHARS = 80
NO_CONTEXT_REPLY = "Không tìm thấy thông tin liên quan trong tài liệu của bạn."


class SummaryError(RuntimeError):
    """Raised when document summarization fails."""


class SessionNotFoundError(Exception):
    """Raised when a chat session does not exist or does not belong to the user."""


class RagServiceError(RuntimeError):
    """Raised when embedding, vector retrieval, or LLM generation fails."""


def _extract_clean_text(content: Any, *, error_cls: type[Exception] = SummaryError) -> str:
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        text = "".join(parts)
    else:
        raise error_cls("LLM returned invalid content")

    if "</think>" in text:
        text = text.rsplit("</think>", 1)[1]
    text = text.strip()
    if not text or text.startswith("<think>"):
        raise error_cls("LLM returned empty content")
    return text


def _extract_chunk_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "".join(parts)
    return ""


class _ThinkTagStreamFilter:
    """Suppress leading <think>...</think> blocks while streaming tokens."""

    _OPEN = "<think>"
    _CLOSE = "</think>"

    def __init__(self) -> None:
        self._state = "start"
        self._buffer = ""

    def feed(self, piece: str) -> str:
        if not piece:
            return ""
        if self._state == "passthrough":
            return piece

        self._buffer += piece
        if self._state == "start":
            stripped = self._buffer.lstrip()
            if not stripped:
                return ""
            if self._OPEN.startswith(stripped):
                return ""
            if stripped.startswith(self._OPEN):
                self._state = "in_think"
                self._buffer = stripped[len(self._OPEN) :]
            else:
                self._state = "passthrough"
                out = self._buffer
                self._buffer = ""
                return out

        if self._state == "in_think":
            end_idx = self._buffer.find(self._CLOSE)
            if end_idx == -1:
                if len(self._buffer) > len(self._CLOSE):
                    self._buffer = self._buffer[-len(self._CLOSE) :]
                return ""
            remainder = self._buffer[end_idx + len(self._CLOSE) :].lstrip("\r\n ")
            self._buffer = ""
            self._state = "passthrough"
            return remainder

        return ""

    def flush(self) -> str:
        if self._state == "start" and self._buffer:
            out = self._buffer
            self._buffer = ""
            self._state = "passthrough"
            return out
        return ""


def _format_sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _extract_model_name(response: Any, llm: Any) -> str:
    metadata = getattr(response, "response_metadata", None)
    if isinstance(metadata, dict):
        for key in ("model_name", "model"):
            value = metadata.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    direct_model = getattr(llm, "model", None)
    if isinstance(direct_model, str) and direct_model.strip():
        return direct_model.strip()
    return get_settings().gemini_default_model


def _make_auto_title(question: str) -> str:
    collapsed = " ".join(question.split())
    if len(collapsed) <= AUTO_TITLE_MAX_CHARS:
        return collapsed
    return collapsed[: AUTO_TITLE_MAX_CHARS - 3].rstrip() + "..."


async def summarize_document_preview(
    filename: str,
    preview_text: str,
    *,
    llm: Any | None = None,
) -> str:
    """Summarize the opening ~3 pages of a document using the configured chat LLM."""
    cleaned = preview_text.strip()
    if not cleaned:
        raise SummaryError("Preview text is empty")

    client = llm or get_chat_llm(reasoning=False)
    messages = [
        SystemMessage(content=SUMMARY_SYSTEM_PROMPT),
        HumanMessage(content=build_summary_user_prompt(filename, cleaned)),
    ]
    try:
        response = await client.ainvoke(messages)
    except Exception as exc:
        raise SummaryError(f"LLM summary request failed: {exc}") from exc

    return _extract_clean_text(getattr(response, "content", None), error_cls=SummaryError)


async def index_knowledge_file_record(
    db: AsyncSession,
    file_id: UUID,
    *,
    storage_for_backend: Callable[[str | None], ObjectStorage] = ObjectStorage.for_backend,
    embedding_service: EmbeddingService | None = None,
    vector_store: QdrantVectorStore | None = None,
    summarizer: Callable[[str, str], Awaitable[str]] = summarize_document_preview,
) -> IndexingResult:
    """Download a file from storage, parse, summarize, chunk, embed, and upsert into Qdrant."""
    record = await db.get(KnowledgeFile, file_id)
    if record is None:
        logger.warning("KnowledgeFile %s not found; skipping indexing", file_id)
        return IndexingResult(file_id=file_id, status="missing", chunks=0)

    record.status = "processing"
    record.error = None
    await db.commit()

    owns_store = vector_store is None
    store = vector_store or QdrantVectorStore()
    embedder = embedding_service or EmbeddingService()

    try:
        storage = storage_for_backend(record.storage_backend)
        content = await storage.get(record.storage_key)

        parsed = await asyncio.to_thread(parse_document, record.name, content)
        chunks = await asyncio.to_thread(chunk_text, parsed.text)
        if not chunks:
            raise DocumentParseError("No chunks produced from document")

        summary: str | None = None
        if parsed.preview_text:
            try:
                summary = await summarizer(record.name, parsed.preview_text)
            except Exception:
                logger.warning(
                    "Failed to generate summary for KnowledgeFile %s; continuing indexing",
                    record.id,
                    exc_info=True,
                )

        vectors = await embedder.embed_documents([chunk.content for chunk in chunks])
        vector_records = [
            ChunkVectorRecord(
                user_id=record.user_id,
                folder_id=record.folder_id,
                file_id=record.id,
                filename=record.name,
                chunk_index=chunk.index,
                word_count=chunk.word_count,
                mode=chunk.mode,
                headings=chunk.headings,
                content=chunk.content,
                vector=vector,
            )
            for chunk, vector in zip(chunks, vectors, strict=True)
        ]

        await store.ensure_collection()
        await store.delete_by_file(user_id=record.user_id, file_id=record.id)
        await store.upsert_chunks(vector_records)

        record.status = "ready"
        record.chunks = len(chunks)
        record.error = None
        if summary:
            existing_meta = dict(record._metadata) if isinstance(record._metadata, dict) else {}
            existing_meta["summary"] = summary
            record._metadata = existing_meta
        await db.commit()
        logger.info("Indexed KnowledgeFile %s (%d chunks)", record.id, len(chunks))
        return IndexingResult(file_id=record.id, status="ready", chunks=len(chunks))

    except DocumentParseError as exc:
        # Permanent content/format error: mark failed without triggering Celery retries.
        error_text = str(exc)[:_MAX_ERROR_LENGTH]
        await db.rollback()
        record = await db.get(KnowledgeFile, file_id)
        if record is not None:
            record.status = "failed"
            record.error = error_text
            await db.commit()
        logger.warning("Permanent parse failure for KnowledgeFile %s: %s", file_id, error_text)
        return IndexingResult(file_id=file_id, status="failed", chunks=0, error=error_text)

    except Exception as exc:
        error_text = str(exc)[:_MAX_ERROR_LENGTH]
        await db.rollback()
        record = await db.get(KnowledgeFile, file_id)
        if record is not None:
            record.status = "failed"
            record.error = error_text
            await db.commit()
        logger.exception("Indexing failed for KnowledgeFile %s", file_id)
        raise

    finally:
        if owns_store:
            await store.close()


async def _load_scope_file_summaries(
    db: AsyncSession,
    *,
    user_id: UUID,
    folder_ids: Sequence[UUID],
    file_ids: Sequence[UUID],
) -> list[tuple[str, str]]:
    """Load (filename, summary) pairs from KnowledgeFile._metadata in the session scope."""
    stmt = select(KnowledgeFile).where(
        KnowledgeFile.user_id == user_id,
        KnowledgeFile.status == "ready",
    )
    if folder_ids and file_ids:
        stmt = stmt.where(
            or_(
                KnowledgeFile.folder_id.in_(folder_ids),
                KnowledgeFile.id.in_(file_ids),
            )
        )
    elif folder_ids:
        stmt = stmt.where(KnowledgeFile.folder_id.in_(folder_ids))
    elif file_ids:
        stmt = stmt.where(KnowledgeFile.id.in_(file_ids))

    files = list(
        (
            await db.scalars(
                stmt.order_by(KnowledgeFile.updated_at.desc()).limit(MAX_SUMMARY_FILES)
            )
        ).all()
    )
    summaries: list[tuple[str, str]] = []
    for file_record in files:
        meta = getattr(file_record, "_metadata", None)
        if isinstance(meta, dict):
            summary = meta.get("summary")
            if isinstance(summary, str) and summary.strip():
                summaries.append((file_record.name, summary.strip()))
    return summaries


async def rewrite_question(
    question: str,
    *,
    file_summaries: Sequence[tuple[str, str]] = (),
    latest_messages: Sequence[tuple[str, str]] = (),
    llm: Any | None = None,
) -> str:
    """Rewrite a user question into a standalone search query using summaries and latest turn."""
    cleaned = question.strip()
    if not cleaned:
        raise ValueError("question cannot be empty")

    client = llm or get_chat_llm(reasoning=False)
    messages = [
        SystemMessage(content=REWRITE_SYSTEM_PROMPT),
        HumanMessage(
            content=build_rewrite_user_prompt(
                cleaned,
                file_summaries=file_summaries,
                latest_messages=latest_messages,
            )
        ),
    ]
    try:
        response = await client.ainvoke(messages)
        rewritten = _extract_clean_text(
            getattr(response, "content", None),
            error_cls=RagServiceError,
        )
        return rewritten.strip().strip('"').strip("'") or cleaned
    except Exception:
        logger.warning("Query rewrite failed; falling back to original question", exc_info=True)
        return cleaned


async def _prepare_rag_turn(
    db: AsyncSession,
    *,
    user_id: UUID,
    session_id: UUID,
    question: str,
    top_k: int = 5,
    embedding_service: EmbeddingService | None = None,
    vector_store: QdrantVectorStore | None = None,
    rewrite_llm: Any | None = None,
) -> dict[str, Any]:
    """Validate session, rewrite question, retrieve chunks, and build LLM messages."""
    cleaned_question = question.strip()
    if not cleaned_question:
        raise ValueError("question cannot be empty")

    session_repo = ChatSessionRepository(db)
    message_repo = ChatMessageRepository(db)

    chat_session = await session_repo.get_by_id(session_id=session_id, user_id=user_id)
    if chat_session is None:
        raise SessionNotFoundError("Chat session not found")

    folder_ids = [folder.id for folder in chat_session.folders]
    file_ids = [file.id for file in chat_session.files]

    recent_messages = await message_repo.list_recent(
        session_id=session_id,
        user_id=user_id,
        limit=HISTORY_WINDOW,
    )
    file_summaries = await _load_scope_file_summaries(
        db,
        user_id=user_id,
        folder_ids=folder_ids,
        file_ids=file_ids,
    )

    latest_for_rewrite = (
        [(recent_messages[-1].role, recent_messages[-1].content)]
        if recent_messages
        else []
    )
    rewritten_question = await rewrite_question(
        cleaned_question,
        file_summaries=file_summaries,
        latest_messages=latest_for_rewrite,
        llm=rewrite_llm,
    )

    embedder = embedding_service or EmbeddingService()
    owns_store = vector_store is None
    store = vector_store or QdrantVectorStore()
    try:
        try:
            query_vector = await embedder.embed_query(rewritten_question)
        except EmbeddingError as exc:
            raise RagServiceError(f"Failed to embed question: {exc}") from exc

        try:
            hits = await store.hybrid_search(
                user_id=user_id,
                query_vector=query_vector,
                query_text=rewritten_question,
                limit=top_k,
                folder_ids=folder_ids or None,
                file_ids=file_ids or None,
            )
        except VectorStoreError as exc:
            raise RagServiceError(f"Vector search failed: {exc}") from exc
    finally:
        if owns_store:
            await store.close()

    sources = [
        MessageSource(
            file_id=hit.file_id,
            filename=hit.filename,
            folder_id=hit.folder_id,
            chunk_index=hit.chunk_index,
            headings=list(hit.headings),
            score=hit.score,
            snippet=hit.content[:MAX_SNIPPET_CHARS].strip(),
        )
        for hit in hits
    ]

    llm_messages: list[BaseMessage] = []
    if hits:
        retrieved_contexts = [
            (hit.filename, hit.headings, hit.content) for hit in hits
        ]
        llm_messages.append(SystemMessage(content=RAG_QA_SYSTEM_PROMPT))
        for msg in recent_messages:
            if msg.role == "user":
                llm_messages.append(HumanMessage(content=msg.content))
            elif msg.role == "assistant":
                llm_messages.append(AIMessage(content=msg.content))
        llm_messages.append(
            HumanMessage(
                content=build_rag_qa_user_prompt(
                    rewritten_question,
                    file_summaries=file_summaries,
                    retrieved_contexts=retrieved_contexts,
                )
            )
        )

    return {
        "chat_session": chat_session,
        "message_repo": message_repo,
        "cleaned_question": cleaned_question,
        "rewritten_question": rewritten_question,
        "sources": sources,
        "llm_messages": llm_messages,
    }


async def _persist_qa_turn(
    db: AsyncSession,
    *,
    chat_session: Any,
    message_repo: ChatMessageRepository,
    user_id: UUID,
    session_id: UUID,
    question: str,
    reply: str,
    sources: Sequence[MessageSource],
) -> Any:
    try:
        if not chat_session.title:
            chat_session.title = _make_auto_title(question)

        await message_repo.create(
            session_id=session_id,
            user_id=user_id,
            role="user",
            content=question,
        )
        assistant_msg = await message_repo.create(
            session_id=session_id,
            user_id=user_id,
            role="assistant",
            content=reply,
            sources=[source.model_dump(mode="json") for source in sources] or None,
        )
        await db.commit()
        return assistant_msg
    except Exception:
        await db.rollback()
        raise


async def ask_in_session(
    db: AsyncSession,
    *,
    user_id: UUID,
    session_id: UUID,
    question: str,
    top_k: int = 5,
    reasoning: bool = False,
    embedding_service: EmbeddingService | None = None,
    vector_store: QdrantVectorStore | None = None,
    llm: Any | None = None,
    rewrite_llm: Any | None = None,
) -> AskResponse:
    """Run rewrite -> hybrid search -> grounded LLM answer -> persist history."""
    turn = await _prepare_rag_turn(
        db,
        user_id=user_id,
        session_id=session_id,
        question=question,
        top_k=top_k,
        embedding_service=embedding_service,
        vector_store=vector_store,
        rewrite_llm=rewrite_llm or llm,
    )

    sources: list[MessageSource] = turn["sources"]
    if not sources:
        reply = NO_CONTEXT_REPLY
        model_name = "none"
    else:
        chat_llm = llm or get_chat_llm(reasoning=reasoning)
        try:
            response = await chat_llm.ainvoke(turn["llm_messages"])
        except Exception as exc:
            raise RagServiceError(f"LLM generation failed: {exc}") from exc

        reply = _extract_clean_text(
            getattr(response, "content", None),
            error_cls=RagServiceError,
        )
        model_name = _extract_model_name(response, chat_llm)

    assistant_msg = await _persist_qa_turn(
        db,
        chat_session=turn["chat_session"],
        message_repo=turn["message_repo"],
        user_id=user_id,
        session_id=session_id,
        question=turn["cleaned_question"],
        reply=reply,
        sources=sources,
    )

    return AskResponse(
        session_id=session_id,
        message_id=assistant_msg.id,
        question=turn["cleaned_question"],
        rewritten_question=turn["rewritten_question"],
        reply=reply,
        model=model_name,
        sources=sources,
    )


async def prepare_stream_ask_in_session(
    db: AsyncSession,
    *,
    user_id: UUID,
    session_id: UUID,
    question: str,
    top_k: int = 5,
    reasoning: bool = False,
    embedding_service: EmbeddingService | None = None,
    vector_store: QdrantVectorStore | None = None,
    llm: Any | None = None,
    rewrite_llm: Any | None = None,
) -> AsyncIterator[str]:
    """Prepare retrieval before streaming so HTTP 404/400/502 errors surface cleanly."""
    turn = await _prepare_rag_turn(
        db,
        user_id=user_id,
        session_id=session_id,
        question=question,
        top_k=top_k,
        embedding_service=embedding_service,
        vector_store=vector_store,
        rewrite_llm=rewrite_llm or llm,
    )

    async def _event_stream() -> AsyncIterator[str]:
        sources: list[MessageSource] = turn["sources"]
        serialized_sources = [source.model_dump(mode="json") for source in sources]

        yield _format_sse(
            "meta",
            {
                "session_id": str(session_id),
                "rewritten_question": turn["rewritten_question"],
                "sources": serialized_sources,
            },
        )

        if not sources:
            reply = NO_CONTEXT_REPLY
            model_name = "none"
            yield _format_sse("token", {"text": reply})
        else:
            chat_llm = llm or get_chat_llm(reasoning=reasoning)
            think_filter = _ThinkTagStreamFilter()
            collected: list[str] = []
            model_name: str | None = None

            try:
                async for chunk in chat_llm.astream(turn["llm_messages"]):
                    metadata = getattr(chunk, "response_metadata", None)
                    if isinstance(metadata, dict) and model_name is None:
                        for key in ("model_name", "model"):
                            val = metadata.get(key)
                            if isinstance(val, str) and val.strip():
                                model_name = val.strip()
                                break
                    piece = _extract_chunk_text(getattr(chunk, "content", None))
                    visible = think_filter.feed(piece)
                    if visible:
                        collected.append(visible)
                        yield _format_sse("token", {"text": visible})

                tail = think_filter.flush()
                if tail:
                    collected.append(tail)
                    yield _format_sse("token", {"text": tail})
            except Exception as exc:
                logger.exception("LLM streaming failed for session %s", session_id)
                yield _format_sse("error", {"detail": f"LLM streaming failed: {exc}"})
                return

            reply = "".join(collected).strip()
            if not reply:
                yield _format_sse("error", {"detail": "LLM returned empty content"})
                return
            if model_name is None:
                model_name = _extract_model_name(None, chat_llm)

        assistant_msg = await _persist_qa_turn(
            db,
            chat_session=turn["chat_session"],
            message_repo=turn["message_repo"],
            user_id=user_id,
            session_id=session_id,
            question=turn["cleaned_question"],
            reply=reply,
            sources=sources,
        )
        yield _format_sse(
            "done",
            {
                "session_id": str(session_id),
                "message_id": str(assistant_msg.id),
                "question": turn["cleaned_question"],
                "rewritten_question": turn["rewritten_question"],
                "reply": reply,
                "model": model_name,
                "sources": serialized_sources,
            },
        )

    return _event_stream()
