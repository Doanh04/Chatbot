"""Unit tests for the /chat endpoint and LLM fallback selection."""

from __future__ import annotations

from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

from fastapi.testclient import TestClient
from pydantic import SecretStr

from chatbot.api.app import app
from chatbot.api.auth import CurrentUser, get_current_user
from chatbot.core.config import get_chat_llm


class ChatLlmSelectionTests(unittest.TestCase):
    @patch("chatbot.core.config.get_gemini_llm_with_fallbacks", return_value="gemini-chain")
    @patch("chatbot.core.config.get_settings")
    def test_uses_gemini_fallbacks_when_api_key_is_set(
        self, mock_settings, mock_gemini_chain
    ) -> None:
        mock_settings.return_value = SimpleNamespace(gemini_api_key=SecretStr("secret-key"))
        result = get_chat_llm(reasoning=True)
        self.assertEqual(result, "gemini-chain")
        mock_gemini_chain.assert_called_once_with(model=None, reasoning=True)

    @patch("chatbot.core.config.get_llm", return_value="ollama-local")
    @patch("chatbot.core.config.get_settings")
    def test_falls_back_to_local_ollama_when_api_key_missing(
        self, mock_settings, mock_ollama
    ) -> None:
        mock_settings.return_value = SimpleNamespace(gemini_api_key=None)
        result = get_chat_llm(reasoning=False)
        self.assertEqual(result, "ollama-local")
        mock_ollama.assert_called_once_with(reasoning=False)


class ChatEndpointTests(unittest.TestCase):
    def setUp(self) -> None:
        self.user = CurrentUser(id=uuid.uuid4(), username="demo", roles=("USER",))
        app.dependency_overrides[get_current_user] = lambda: self.user
        self.addCleanup(app.dependency_overrides.clear)
        self.client = TestClient(app)

    def test_chat_returns_reply_and_actual_model_name(self) -> None:
        fake_llm = MagicMock()
        fake_llm.ainvoke = AsyncMock(
            return_value=SimpleNamespace(
                content="<think>internal</think>\nXin chào bạn!",
                response_metadata={"model_name": "gemini-3.5-flash-lite"},
            )
        )
        with patch("chatbot.api.app.get_chat_llm", return_value=fake_llm) as get_llm_mock:
            response = self.client.post("/chat", json={"message": "Chào", "reasoning": False})

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            response.json(),
            {"reply": "Xin chào bạn!", "model": "gemini-3.5-flash-lite"},
        )
        get_llm_mock.assert_called_once_with(reasoning=False)

    def test_chat_supports_list_content_and_maps_llm_error_to_502(self) -> None:
        fake_llm = MagicMock()
        fake_llm.ainvoke = AsyncMock(
            return_value=SimpleNamespace(
                content=[{"type": "text", "text": "Trả lời từ Gemini"}],
                response_metadata={"model": "qwen3-vi:latest"},
            )
        )
        with patch("chatbot.api.app.get_chat_llm", return_value=fake_llm):
            response = self.client.post("/chat", json={"message": "Hi"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {"reply": "Trả lời từ Gemini", "model": "qwen3-vi:latest"},
        )

        failing_llm = MagicMock()
        failing_llm.ainvoke = AsyncMock(side_effect=RuntimeError("all models failed"))
        with patch("chatbot.api.app.get_chat_llm", return_value=failing_llm):
            response = self.client.post("/chat", json={"message": "Hi"})
        self.assertEqual(response.status_code, 502)


if __name__ == "__main__":
    unittest.main()
