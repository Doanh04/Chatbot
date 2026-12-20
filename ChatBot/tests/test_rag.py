"""Unit tests for query rewriting, RAG QA service, and /sessions HTTP endpoints."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

from fastapi.testclient import TestClient

from chatbot.api.app import app
from chatbot.api.auth import CurrentUser, get_current_user
from chatbot.core.db.session import get_db
from chatbot.schemas.chat_session import AskResponse, MessageSource
from chatbot.schemas.vector_store import VectorSearchHit
from chatbot.service.service import (
    NO_CONTEXT_REPLY,
    RagServiceError,
    SessionNotFoundError,
    ask_in_session,
    prepare_stream_ask_in_session,
    rewrite_question,
)


def _session_record(
    *,
    user_id: uuid.UUID,
    session_id: uuid.UUID | None = None,
    title: str | None = None,
    folder_ids: list[uuid.UUID] | None = None,
    file_ids: list[uuid.UUID] | None = None,
) -> SimpleNamespace:
    now = datetime.now(timezone.utc)
    return SimpleNamespace(
        id=session_id or uuid.uuid4(),
        user_id=user_id,
        title=title,
        folders=[SimpleNamespace(id=fid) for fid in (folder_ids or [])],
        files=[SimpleNamespace(id=fid) for fid in (file_ids or [])],
        created_at=now,
        updated_at=now,
    )


class QueryRewriteTests(unittest.IsolatedAsyncioTestCase):
    async def test_rewrite_uses_summaries_and_latest_message_and_strips_think(self) -> None:
        fake_llm = MagicMock()
        fake_llm.ainvoke = AsyncMock(
            return_value=SimpleNamespace(
                content="<think>resolve pronoun</think>\nChính sách nghỉ phép năm cho nhân viên chính thức là bao nhiêu ngày?"
            )
        )

        rewritten = await rewrite_question(
            "Thế còn phép năm thì sao?",
            file_summaries=[("noi_quy.pdf", "Quy định chế độ làm việc và nghỉ phép của công ty.")],
            latest_messages=[("assistant", "Nhân viên chính thức được đóng BHXH đầy đủ.")],
            llm=fake_llm,
        )

        self.assertEqual(
            rewritten,
            "Chính sách nghỉ phép năm cho nhân viên chính thức là bao nhiêu ngày?",
        )
        sent_messages = fake_llm.ainvoke.await_args.args[0]
        self.assertIn("noi_quy.pdf", sent_messages[1].content)
        self.assertIn("BHXH", sent_messages[1].content)

    async def test_rewrite_falls_back_to_original_question_on_error(self) -> None:
        bad_llm = MagicMock()
        bad_llm.ainvoke = AsyncMock(side_effect=RuntimeError("llm down"))

        rewritten = await rewrite_question("Câu hỏi gốc", llm=bad_llm)
        self.assertEqual(rewritten, "Câu hỏi gốc")


class RagServiceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.user_id = uuid.uuid4()
        self.session_id = uuid.uuid4()
        self.folder_id = uuid.uuid4()
        self.file_id = uuid.uuid4()

    async def test_ask_in_session_full_rag_flow_with_rewrite_and_summary(self) -> None:
        chat_session = _session_record(
            user_id=self.user_id,
            session_id=self.session_id,
            title=None,
            folder_ids=[self.folder_id],
        )
        prev_msg = SimpleNamespace(role="assistant", content="Công ty làm việc từ thứ 2 đến thứ 6.")
        file_with_summary = SimpleNamespace(
            name="noi_quy.pdf",
            _metadata={"summary": "Nội quy lao động và chế độ nghỉ phép năm."},
        )
        assistant_msg = SimpleNamespace(id=uuid.uuid4())

        db = AsyncMock()
        summary_scalars = MagicMock()
        summary_scalars.all.return_value = [file_with_summary]
        db.scalars.return_value = summary_scalars

        embedder = MagicMock()
        embedder.embed_query = AsyncMock(return_value=[0.1, 0.2, 0.3, 0.4])

        store = MagicMock()
        store.hybrid_search = AsyncMock(
            return_value=[
                VectorSearchHit(
                    point_id="p1",
                    score=0.88,
                    file_id=self.file_id,
                    folder_id=self.folder_id,
                    filename="noi_quy.pdf",
                    chunk_index=0,
                    headings=("II. Chế độ nghỉ phép",),
                    content="Nhân viên chính thức có 12 ngày nghỉ phép hưởng lương mỗi năm.",
                )
            ]
        )

        rewrite_llm = MagicMock()
        rewrite_llm.ainvoke = AsyncMock(
            return_value=SimpleNamespace(content="Chế độ nghỉ phép năm của nhân viên chính thức")
        )
        answer_llm = MagicMock()
        answer_llm.ainvoke = AsyncMock(
            return_value=SimpleNamespace(
                content="Nhân viên chính thức được hưởng 12 ngày nghỉ phép có lương mỗi năm.",
                response_metadata={"model_name": "gemini-3.5-flash-lite"},
            )
        )

        with (
            patch("chatbot.service.service.ChatSessionRepository") as session_repo_cls,
            patch("chatbot.service.service.ChatMessageRepository") as msg_repo_cls,
        ):
            session_repo_cls.return_value.get_by_id = AsyncMock(return_value=chat_session)
            msg_repo_cls.return_value.list_recent = AsyncMock(return_value=[prev_msg])
            msg_repo_cls.return_value.create = AsyncMock(
                side_effect=[SimpleNamespace(id=uuid.uuid4()), assistant_msg]
            )

            result = await ask_in_session(
                db,
                user_id=self.user_id,
                session_id=self.session_id,
                question="Phép năm bao nhiêu ngày?",
                top_k=5,
                embedding_service=embedder,
                vector_store=store,
                llm=answer_llm,
                rewrite_llm=rewrite_llm,
            )

        self.assertEqual(result.message_id, assistant_msg.id)
        self.assertEqual(
            result.rewritten_question,
            "Chế độ nghỉ phép năm của nhân viên chính thức",
        )
        self.assertEqual(result.model, "gemini-3.5-flash-lite")
        self.assertEqual(len(result.sources), 1)
        self.assertEqual(chat_session.title, "Phép năm bao nhiêu ngày?")
        embedder.embed_query.assert_awaited_once_with(
            "Chế độ nghỉ phép năm của nhân viên chính thức"
        )
        store.hybrid_search.assert_awaited_once()
        # Verify summary was included in the QA prompt sent to answer_llm.
        qa_messages = answer_llm.ainvoke.await_args.args[0]
        self.assertIn("Nội quy lao động và chế độ nghỉ phép năm.", qa_messages[-1].content)
        self.assertIn("No citations or reference numbers", qa_messages[0].content)
        db.commit.assert_awaited_once()

    async def test_ask_in_session_returns_no_context_reply_when_qdrant_empty(self) -> None:
        chat_session = _session_record(
            user_id=self.user_id,
            session_id=self.session_id,
            title="Existing",
        )
        assistant_msg = SimpleNamespace(id=uuid.uuid4())

        db = AsyncMock()
        empty_scalars = MagicMock()
        empty_scalars.all.return_value = []
        db.scalars.return_value = empty_scalars

        embedder = MagicMock()
        embedder.embed_query = AsyncMock(return_value=[0.1, 0.2, 0.3, 0.4])
        store = MagicMock()
        store.hybrid_search = AsyncMock(return_value=[])
        answer_llm = MagicMock()
        answer_llm.ainvoke = AsyncMock()

        with (
            patch("chatbot.service.service.ChatSessionRepository") as session_repo_cls,
            patch("chatbot.service.service.ChatMessageRepository") as msg_repo_cls,
        ):
            session_repo_cls.return_value.get_by_id = AsyncMock(return_value=chat_session)
            msg_repo_cls.return_value.list_recent = AsyncMock(return_value=[])
            msg_repo_cls.return_value.create = AsyncMock(
                side_effect=[SimpleNamespace(id=uuid.uuid4()), assistant_msg]
            )

            result = await ask_in_session(
                db,
                user_id=self.user_id,
                session_id=self.session_id,
                question="Hỏi gì đó",
                embedding_service=embedder,
                vector_store=store,
                llm=answer_llm,
                rewrite_llm=MagicMock(
                    ainvoke=AsyncMock(return_value=SimpleNamespace(content="Hỏi gì đó"))
                ),
            )

        self.assertEqual(result.reply, NO_CONTEXT_REPLY)
        self.assertEqual(result.model, "none")
        self.assertEqual(result.sources, [])
        answer_llm.ainvoke.assert_not_awaited()
        db.commit.assert_awaited_once()

    async def test_ask_in_session_raises_when_session_missing(self) -> None:
        with patch("chatbot.service.service.ChatSessionRepository") as session_repo_cls:
            session_repo_cls.return_value.get_by_id = AsyncMock(return_value=None)
            with self.assertRaises(SessionNotFoundError):
                await ask_in_session(
                    AsyncMock(),
                    user_id=self.user_id,
                    session_id=self.session_id,
                    question="Hi",
                )

    async def test_stream_ask_filters_think_tags_and_emits_meta_token_done(self) -> None:
        chat_session = _session_record(
            user_id=self.user_id,
            session_id=self.session_id,
            title=None,
            folder_ids=[self.folder_id],
        )
        assistant_msg = SimpleNamespace(id=uuid.uuid4())
        db = AsyncMock()
        summary_scalars = MagicMock()
        summary_scalars.all.return_value = []
        db.scalars.return_value = summary_scalars

        embedder = MagicMock()
        embedder.embed_query = AsyncMock(return_value=[0.1, 0.2, 0.3, 0.4])
        store = MagicMock()
        store.hybrid_search = AsyncMock(
            return_value=[
                VectorSearchHit(
                    point_id="p1",
                    score=0.9,
                    file_id=self.file_id,
                    folder_id=self.folder_id,
                    filename="noi_quy.pdf",
                    chunk_index=0,
                    headings=("I. Quy dinh",),
                    content="Nhan vien co 12 ngay phep nam.",
                )
            ]
        )

        async def _fake_astream(_messages):
            yield SimpleNamespace(content="<thi", response_metadata={"model_name": "gemini-3.5-flash-lite"})
            yield SimpleNamespace(content="nk>nhap suy nghi</think>\nNhan vien ", response_metadata={})
            yield SimpleNamespace(content="co 12 ngay phep.", response_metadata={})

        answer_llm = MagicMock()
        answer_llm.astream = _fake_astream
        rewrite_llm = MagicMock()
        rewrite_llm.ainvoke = AsyncMock(return_value=SimpleNamespace(content="So ngay phep nam"))

        with (
            patch("chatbot.service.service.ChatSessionRepository") as session_repo_cls,
            patch("chatbot.service.service.ChatMessageRepository") as msg_repo_cls,
        ):
            session_repo_cls.return_value.get_by_id = AsyncMock(return_value=chat_session)
            msg_repo_cls.return_value.list_recent = AsyncMock(return_value=[])
            msg_repo_cls.return_value.create = AsyncMock(
                side_effect=[SimpleNamespace(id=uuid.uuid4()), assistant_msg]
            )

            stream = await prepare_stream_ask_in_session(
                db,
                user_id=self.user_id,
                session_id=self.session_id,
                question="Phep nam?",
                embedding_service=embedder,
                vector_store=store,
                llm=answer_llm,
                rewrite_llm=rewrite_llm,
            )
            events = [chunk async for chunk in stream]

        joined = "".join(events)
        self.assertIn("event: meta", joined)
        self.assertIn("event: token", joined)
        self.assertIn("event: done", joined)
        self.assertNotIn("<think>", joined)
        self.assertNotIn("nhap suy nghi", joined)
        self.assertIn("Nhan vien co 12 ngay phep.", joined)
        db.commit.assert_awaited_once()


class ChatSessionEndpointTests(unittest.TestCase):
    def setUp(self) -> None:
        self.user = CurrentUser(id=uuid.uuid4(), username="alice", roles=("USER",))
        self.db = AsyncMock()
        app.dependency_overrides[get_current_user] = lambda: self.user
        app.dependency_overrides[get_db] = lambda: self.db
        self.addCleanup(app.dependency_overrides.clear)
        self.client = TestClient(app)

    def test_session_crud_messages_and_ask_endpoints(self) -> None:
        folder_id = uuid.uuid4()
        session_rec = _session_record(
            user_id=self.user.id,
            title="My Session",
            folder_ids=[folder_id],
        )

        with patch("chatbot.api.chat_session.ChatSessionRepository") as repo_cls:
            repo_cls.return_value.create = AsyncMock(return_value=session_rec)
            resp = self.client.post(
                "/sessions",
                json={"title": "My Session", "folder_ids": [str(folder_id)]},
            )
        self.assertEqual(resp.status_code, 201, resp.text)
        self.assertEqual(resp.json()["folder_ids"], [str(folder_id)])

        with patch("chatbot.api.chat_session.ChatSessionRepository") as repo_cls:
            repo_cls.return_value.list_by_user = AsyncMock(return_value=[session_rec])
            repo_cls.return_value.count_by_user = AsyncMock(return_value=1)
            resp = self.client.get("/sessions")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["total"], 1)

        with patch("chatbot.api.chat_session.ChatSessionRepository") as repo_cls:
            repo_cls.return_value.get_by_id = AsyncMock(return_value=session_rec)
            resp = self.client.get(f"/sessions/{session_rec.id}")
        self.assertEqual(resp.status_code, 200)

        with patch("chatbot.api.chat_session.ChatSessionRepository") as repo_cls:
            repo_cls.return_value.update = AsyncMock(return_value=session_rec)
            resp = self.client.patch(
                f"/sessions/{session_rec.id}",
                json={"title": "Renamed"},
            )
        self.assertEqual(resp.status_code, 200)

        msg = SimpleNamespace(
            id=uuid.uuid4(),
            session_id=session_rec.id,
            role="assistant",
            content="Hello",
            sources=None,
            created_at=datetime.now(timezone.utc),
        )
        with (
            patch("chatbot.api.chat_session.ChatSessionRepository") as s_repo,
            patch("chatbot.api.chat_session.ChatMessageRepository") as m_repo,
        ):
            s_repo.return_value.get_by_id = AsyncMock(return_value=session_rec)
            m_repo.return_value.list_by_session = AsyncMock(return_value=[msg])
            m_repo.return_value.count_by_session = AsyncMock(return_value=1)
            resp = self.client.get(f"/sessions/{session_rec.id}/messages")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["total"], 1)

        ask_out = AskResponse(
            session_id=session_rec.id,
            message_id=msg.id,
            question="Hi?",
            rewritten_question="Hi rewritten?",
            reply="Answer",
            model="gemini-3.5-flash-lite",
            sources=[
                MessageSource(
                    file_id=uuid.uuid4(),
                    filename="a.pdf",
                    chunk_index=0,
                    headings=["I. Intro"],
                    score=0.9,
                    snippet="Snippet",
                )
            ],
        )
        with patch(
            "chatbot.api.chat_session.ask_in_session",
            AsyncMock(return_value=ask_out),
        ):
            resp = self.client.post(
                f"/sessions/{session_rec.id}/ask",
                json={"question": "Hi?"},
            )
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(resp.json()["rewritten_question"], "Hi rewritten?")

        with patch(
            "chatbot.api.chat_session.ask_in_session",
            AsyncMock(side_effect=RagServiceError("qdrant error")),
        ):
            resp = self.client.post(
                f"/sessions/{session_rec.id}/ask",
                json={"question": "Hi?"},
            )
        self.assertEqual(resp.status_code, 502)

        async def _fake_sse():
            yield 'event: meta\ndata: {"session_id": "1"}\n\n'
            yield 'event: token\ndata: {"text": "Hello"}\n\n'
            yield 'event: done\ndata: {"reply": "Hello"}\n\n'

        with patch(
            "chatbot.api.chat_session.prepare_stream_ask_in_session",
            AsyncMock(return_value=_fake_sse()),
        ):
            stream_resp = self.client.post(
                f"/sessions/{session_rec.id}/ask/stream",
                json={"question": "Hi?"},
            )
        self.assertEqual(stream_resp.status_code, 200)
        self.assertTrue(stream_resp.headers["content-type"].startswith("text/event-stream"))
        self.assertIn("event: token", stream_resp.text)
        self.assertIn("event: done", stream_resp.text)

        with patch("chatbot.api.chat_session.ChatSessionRepository") as repo_cls:
            repo_cls.return_value.delete = AsyncMock(return_value=True)
            resp = self.client.delete(f"/sessions/{session_rec.id}")
        self.assertEqual(resp.status_code, 204)

        app.dependency_overrides.pop(get_current_user)
        resp = self.client.get("/sessions")
        self.assertEqual(resp.status_code, 401)


if __name__ == "__main__":
    unittest.main()
