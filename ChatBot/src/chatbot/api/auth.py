"""JWT authentication dependencies matching BackendChatbot HS256 tokens."""

from __future__ import annotations

import base64
import binascii
from collections.abc import Callable
from dataclasses import dataclass
import uuid

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
import jwt
from jwt import InvalidTokenError as PyJWTError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from chatbot.core.config import get_settings
from chatbot.core.db.models.chatbot import revoked_tokens, users
from chatbot.core.db.session import get_db

_bearer_scheme = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class TokenClaims:
    """Verified claims extracted from a backend-issued JWT."""

    user_id: uuid.UUID
    token_id: uuid.UUID
    roles: tuple[str, ...] = ()


@dataclass(frozen=True)
class CurrentUser:
    """Authenticated user identity resolved from a verified JWT and DB lookup."""

    id: uuid.UUID
    username: str
    token_id: uuid.UUID | None = None
    roles: tuple[str, ...] = ()


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def _decode_secret_bytes(raw_secret: str | None) -> bytes:
    if not raw_secret or not raw_secret.strip():
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="JWT authentication is not configured",
        )
    try:
        secret = base64.b64decode(raw_secret.strip(), validate=True)
    except (ValueError, binascii.Error) as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="JWT secret configuration is invalid",
        ) from exc
    if len(secret) < 32:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="JWT secret must contain at least 32 bytes",
        )
    return secret


def decode_token(token: str) -> TokenClaims:
    """Verify HS256 signature, issuer, expiration, and required claims."""
    settings = get_settings()
    raw_secret = (
        settings.auth_jwt_secret_base64.get_secret_value()
        if settings.auth_jwt_secret_base64 is not None
        else None
    )
    secret = _decode_secret_bytes(raw_secret)

    try:
        payload = jwt.decode(
            token,
            secret,
            algorithms=["HS256"],
            issuer=settings.auth_jwt_issuer,
            options={"require": ["sub", "jti", "exp", "iss"]},
        )
    except PyJWTError as exc:
        raise _unauthorized("Invalid or expired authentication token") from exc

    raw_sub = payload.get("sub")
    raw_jti = payload.get("jti")
    if not isinstance(raw_sub, str) or not isinstance(raw_jti, str):
        raise _unauthorized("Token has invalid claims")

    try:
        user_id = uuid.UUID(raw_sub)
        token_id = uuid.UUID(raw_jti)
    except ValueError as exc:
        raise _unauthorized("Token has invalid claims") from exc

    raw_roles = payload.get("roles", [])
    if raw_roles is None:
        roles: tuple[str, ...] = ()
    elif isinstance(raw_roles, list) and all(isinstance(role, str) for role in raw_roles):
        roles = tuple(raw_roles)
    else:
        raise _unauthorized("Token has invalid roles claim")

    return TokenClaims(user_id=user_id, token_id=token_id, roles=roles)


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    db: AsyncSession = Depends(get_db),
) -> CurrentUser:
    """FastAPI dependency that authenticates Bearer JWTs issued by BackendChatbot."""
    if (
        credentials is None
        or credentials.scheme.lower() != "bearer"
        or not credentials.credentials
    ):
        raise _unauthorized("Missing authentication token")

    claims = decode_token(credentials.credentials)

    revoked_id = await db.scalar(
        select(revoked_tokens.c.id).where(revoked_tokens.c.id == claims.token_id).limit(1)
    )
    if revoked_id is not None:
        raise _unauthorized("Token is no longer valid")

    row = (
        await db.execute(
            select(users.c.id, users.c.username).where(users.c.id == claims.user_id).limit(1)
        )
    ).first()
    if row is None:
        raise _unauthorized("Token is no longer valid")

    return CurrentUser(
        id=row.id,
        username=row.username,
        token_id=claims.token_id,
        roles=claims.roles,
    )


def require_roles(*allowed_roles: str) -> Callable[..., CurrentUser]:
    """Build a FastAPI dependency that requires at least one of the specified roles."""
    allowed = set(allowed_roles)

    def _check_roles(
        current_user: CurrentUser = Depends(get_current_user),
    ) -> CurrentUser:
        if not allowed.intersection(current_user.roles):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient permissions",
            )
        return current_user

    return _check_roles
