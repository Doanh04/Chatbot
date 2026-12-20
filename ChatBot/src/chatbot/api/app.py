"""HTTP endpoints for the ChatBot service."""

from typing import Any
import uuid

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from chatbot.api.auth import CurrentUser, get_current_user
from chatbot.api.chat_session import router as chat_session_router
from chatbot.api.knowledge_file import router as knowledge_file_router
from chatbot.api.knowledge_folder import router as knowledge_folder_router
from chatbot.core.config import get_chat_llm, get_settings


class ChatRequest(BaseModel):
    message: str = Field(min_length=1)
    reasoning: bool = False


class ChatResponse(BaseModel):
    reply: str
    model: str


class AuthMeResponse(BaseModel):
    id: uuid.UUID
    username: str
    roles: list[str]


def _extract_reply(content: Any) -> str:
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
        raise HTTPException(status_code=502, detail="LLM returned invalid content")

    if "</think>" in text:
        text = text.rsplit("</think>", 1)[1]
    text = text.strip()
    if not text or text.startswith("<think>"):
        raise HTTPException(status_code=502, detail="LLM returned no final answer")
    return text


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


app = FastAPI(title="ChatBot")
app.include_router(knowledge_folder_router)
app.include_router(knowledge_file_router)
app.include_router(chat_session_router)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/auth/me", response_model=AuthMeResponse)
async def auth_me(
    current_user: CurrentUser = Depends(get_current_user),
) -> AuthMeResponse:
    return AuthMeResponse(
        id=current_user.id,
        username=current_user.username,
        roles=list(current_user.roles),
    )


@app.post("/chat", response_model=ChatResponse)
async def chat(
    request: ChatRequest,
    _current_user: CurrentUser = Depends(get_current_user),
) -> ChatResponse:
    llm = get_chat_llm(reasoning=request.reasoning)
    try:
        response = await llm.ainvoke(request.message)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"LLM request failed: {exc}") from exc

    reply = _extract_reply(getattr(response, "content", None))
    model_name = _extract_model_name(response, llm)
    return ChatResponse(reply=reply, model=model_name)
