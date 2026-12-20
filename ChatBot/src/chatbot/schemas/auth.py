"""Pydantic schemas for JWT claims and authenticated user identity."""

from __future__ import annotations

import uuid

from pydantic import BaseModel, ConfigDict


class TokenClaims(BaseModel):
    """Verified claims extracted from a backend-issued JWT."""

    model_config = ConfigDict(frozen=True)

    user_id: uuid.UUID
    token_id: uuid.UUID
    roles: tuple[str, ...] = ()


class CurrentUser(BaseModel):
    """Authenticated user identity resolved from a verified JWT and DB lookup."""

    model_config = ConfigDict(frozen=True)

    id: uuid.UUID
    username: str
    token_id: uuid.UUID | None = None
    roles: tuple[str, ...] = ()
