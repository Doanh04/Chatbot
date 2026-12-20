import base64
import binascii
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote

import boto3
from botocore.client import BaseClient
from botocore.config import Config
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_core.runnables import RunnableWithFallbacks
from langchain_ollama import ChatOllama
from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


_SETTINGS_CONFIG = SettingsConfigDict(
    env_file=Path(__file__).resolve().parents[4] / ".env",
    env_file_encoding="utf-8",
    extra="ignore",
    case_sensitive=False,
)


class Settings(BaseSettings):
    model_config = _SETTINGS_CONFIG
# Config for the Postgres database connection and Ollama LLM client.
    db_host: str = "localhost"
    db_port: int = Field(default=5432, ge=1, le=65535)
    db_name: str = "chatbot"
    db_user: str = "chatbot"
    db_password: SecretStr = Field(validation_alias=AliasChoices("DB_PASSWORD", "POSTGRES_PASSWORD"))

# Config for the Ollama LLM client.
    ollama_model: str = "qwen3-vi:latest"
    ollama_base_url: str = "http://localhost:11434"

# Config for models served through the Gemini Developer API.
    gemini_api_key: SecretStr | None = None
    gemini_model_35_flash_lite: str = "gemini-3.5-flash-lite"
    gemini_model_31_flash_lite: str = "gemini-3.1-flash-lite"
    gemini_model_gemma_4_26b: str = "gemma-4-26b-a4b-it"
    gemini_model_gemma_4_31b: str = "gemma-4-31b-it"
    gemini_default_model: str = "gemini-3.5-flash-lite"

# Config for embedding models (Gemini Developer API).
    embedding_provider: str = "gemini"
    embedding_model: str = "gemini-embedding-2"
    embedding_dimension: int = Field(default=768, ge=1)
    embedding_max_rpm: int = Field(default=90, ge=1)
    embedding_max_tpm: int = Field(default=27000, ge=1)
    embedding_max_rpd: int = Field(default=900, ge=1)
    embedding_max_retries: int = Field(default=3, ge=0)
    embedding_timeout: int = Field(default=60, ge=1)

# Config for the S3-compatible bucket (Cloudflare R2) for storing files.
    r2_bucket: str | None = None
    r2_endpoint: str | None = None
    r2_access_key_id: str | None = None
    r2_secret_access_key: SecretStr | None = None
    r2_project_prefix: str = "chatbot"
    storage_dir: Path = Path(__file__).resolve().parents[3] / "storage"

# Config for verifying HS256 JWT tokens issued by BackendChatbot.
    auth_jwt_secret_base64: SecretStr | None = None
    auth_jwt_issuer: str = "backend-chatbot"

# Config for the Qdrant vector database.
    qdrant_host: str = "localhost"
    qdrant_port: int = Field(default=6333, ge=1, le=65535)
    qdrant_grpc_port: int = Field(default=6334, ge=1, le=65535)
    qdrant_api_key: SecretStr | None = None
    qdrant_collection: str = "knowledge_chunks"

# Config for the Redis broker used by Celery workers.
    redis_host: str = "localhost"
    redis_port: int = Field(default=6379, ge=1, le=65535)
    redis_db: int = Field(default=0, ge=0, le=15)
    redis_password: SecretStr | None = None

    @property
    def database_url(self) -> URL:
        return URL.create(
            drivername="postgresql+psycopg",
            username=self.db_user,
            password=self.db_password.get_secret_value(),
            host=self.db_host,
            port=self.db_port,
            database=self.db_name,
        )

    @property
    def redis_url(self) -> str:
        password = (
            self.redis_password.get_secret_value()
            if self.redis_password is not None
            else ""
        )
        if password:
            encoded = quote(password, safe="")
            return f"redis://:{encoded}@{self.redis_host}:{self.redis_port}/{self.redis_db}"
        return f"redis://{self.redis_host}:{self.redis_port}/{self.redis_db}"


@lru_cache
def get_settings() -> Settings:
    return Settings()


@lru_cache
def get_jwt_secret() -> bytes:
    """Decode and validate the shared HS256 JWT secret from AUTH_JWT_SECRET_BASE64."""
    settings = get_settings()
    if (
        settings.auth_jwt_secret_base64 is None
        or not settings.auth_jwt_secret_base64.get_secret_value().strip()
    ):
        raise ValueError("AUTH_JWT_SECRET_BASE64 is required for JWT verification")
    try:
        secret = base64.b64decode(
            settings.auth_jwt_secret_base64.get_secret_value().strip(),
            validate=True,
        )
    except (ValueError, binascii.Error) as exc:
        raise ValueError("AUTH_JWT_SECRET_BASE64 must be valid Base64") from exc
    if len(secret) < 32:
        raise ValueError("AUTH_JWT_SECRET_BASE64 must contain at least 32 random bytes")
    return secret


@lru_cache
def get_r2_client() -> BaseClient:
    """Return an S3-compatible client configured for Cloudflare R2."""
    settings = get_settings()
    if not all((settings.r2_bucket, settings.r2_endpoint, settings.r2_access_key_id)) or (
        settings.r2_secret_access_key is None
        or not settings.r2_secret_access_key.get_secret_value()
    ):
        raise ValueError("R2_BUCKET, R2_ENDPOINT and R2 API keys are required to use R2")
    return boto3.client(
        service_name="s3",
        endpoint_url=settings.r2_endpoint,
        aws_access_key_id=settings.r2_access_key_id,
        aws_secret_access_key=settings.r2_secret_access_key.get_secret_value(),
        region_name="auto",
        config=Config(signature_version="s3v4"),
    )


@lru_cache
def get_llm(reasoning: bool = False) -> ChatOllama:
    """Return a configured Ollama client with the requested thinking mode."""
    settings = get_settings()
    return ChatOllama(
        model=settings.ollama_model,
        base_url=settings.ollama_base_url,
        reasoning=reasoning,
        client_kwargs={"timeout": 180},
    )


@lru_cache
def get_gemini_llm(model: str | None = None) -> ChatGoogleGenerativeAI:
    """Return a Gemini API client for one of the four configured models."""
    settings = get_settings()
    if settings.gemini_api_key is None or not settings.gemini_api_key.get_secret_value():
        raise ValueError("GEMINI_API_KEY is required to use Gemini models")

    configured_models = {
        settings.gemini_model_35_flash_lite,
        settings.gemini_model_31_flash_lite,
        settings.gemini_model_gemma_4_26b,
        settings.gemini_model_gemma_4_31b,
    }
    selected_model = model or settings.gemini_default_model
    if selected_model not in configured_models:
        raise ValueError(f"Gemini model is not configured: {selected_model}")

    return ChatGoogleGenerativeAI(
        model=selected_model,
        api_key=settings.gemini_api_key.get_secret_value(),
    )


@lru_cache
def get_gemini_llm_with_fallbacks(
    model: str | None = None,
    reasoning: bool = False,
) -> RunnableWithFallbacks:
    """Try Gemini models in order, then use the local Ollama model on errors."""
    settings = get_settings()
    primary = get_gemini_llm(model)
    models = dict.fromkeys((
        settings.gemini_model_35_flash_lite,
        settings.gemini_model_31_flash_lite,
        settings.gemini_model_gemma_4_26b,
        settings.gemini_model_gemma_4_31b,
    ))
    fallbacks = [get_gemini_llm(name) for name in models if name != primary.model]
    fallbacks.append(get_llm(reasoning=reasoning))
    return primary.with_fallbacks(fallbacks)


def get_chat_llm(
    model: str | None = None,
    reasoning: bool = False,
) -> RunnableWithFallbacks | ChatOllama:
    """Use Gemini with fallbacks when GEMINI_API_KEY is configured, else local Ollama."""
    settings = get_settings()
    if settings.gemini_api_key is not None and settings.gemini_api_key.get_secret_value().strip():
        return get_gemini_llm_with_fallbacks(model=model, reasoning=reasoning)
    return get_llm(reasoning=reasoning)
