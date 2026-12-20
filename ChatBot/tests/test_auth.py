"""Unit tests for HS256 JWT verification and FastAPI auth dependencies."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
import jwt
from pydantic import SecretStr

from chatbot.api.auth import (
    CurrentUser,
    TokenClaims,
    decode_token,
    get_current_user,
    require_roles,
)
from chatbot.core.config import get_jwt_secret

_RAW_SECRET = b"0123456789abcdef0123456789abcdef"
_SECRET_B64 = base64.b64encode(_RAW_SECRET).decode("ascii")
_ISSUER = "backend-chatbot"


def _make_token(
    *,
    secret: bytes = _RAW_SECRET,
    issuer: str | None = _ISSUER,
    user_id: str | None = None,
    token_id: str | None = None,
    roles: object = ("USER",),
    expires_delta: timedelta = timedelta(minutes=30),
    include_exp: bool = True,
) -> str:
    now = datetime.now(timezone.utc)
    payload: dict[str, object] = {
        "iat": int(now.timestamp()),
    }
    if issuer is not None:
        payload["iss"] = issuer
    if user_id is not None:
        payload["sub"] = user_id
    if token_id is not None:
        payload["jti"] = token_id
    if roles is not None:
        payload["roles"] = list(roles) if isinstance(roles, tuple) else roles
    if include_exp:
        payload["exp"] = int((now + expires_delta).timestamp())
    return jwt.encode(payload, secret, algorithm="HS256")


class JwtSecretConfigTests(unittest.TestCase):
    def tearDown(self) -> None:
        get_jwt_secret.cache_clear()

    @patch("chatbot.core.config.get_settings")
    def test_valid_secret(self, mock_settings) -> None:
        mock_settings.return_value = SimpleNamespace(
            auth_jwt_secret_base64=SecretStr(_SECRET_B64)
        )
        self.assertEqual(get_jwt_secret(), _RAW_SECRET)

    @patch("chatbot.core.config.get_settings")
    def test_missing_or_short_or_invalid_secret(self, mock_settings) -> None:
        for value in (
            None,
            SecretStr(""),
            SecretStr("not-base64!!!"),
            SecretStr(base64.b64encode(b"short").decode()),
        ):
            get_jwt_secret.cache_clear()
            mock_settings.return_value = SimpleNamespace(auth_jwt_secret_base64=value)
            with self.assertRaises(ValueError):
                get_jwt_secret()


class DecodeTokenTests(unittest.TestCase):
    def setUp(self) -> None:
        self.user_id = uuid.uuid4()
        self.token_id = uuid.uuid4()
        self.settings = SimpleNamespace(
            auth_jwt_secret_base64=SecretStr(_SECRET_B64),
            auth_jwt_issuer=_ISSUER,
        )

    def test_decode_valid_token(self) -> None:
        token = _make_token(
            user_id=str(self.user_id),
            token_id=str(self.token_id),
            roles=("USER", "ADMIN"),
        )
        with patch("chatbot.api.auth.get_settings", return_value=self.settings):
            claims = decode_token(token)
        self.assertEqual(
            claims,
            TokenClaims(
                user_id=self.user_id,
                token_id=self.token_id,
                roles=("USER", "ADMIN"),
            ),
        )

    def test_reject_expired_wrong_secret_wrong_issuer_and_bad_claims(self) -> None:
        bad_tokens = [
            _make_token(
                user_id=str(self.user_id),
                token_id=str(self.token_id),
                expires_delta=timedelta(minutes=-1),
            ),
            _make_token(
                secret=b"fedcba9876543210fedcba9876543210",
                user_id=str(self.user_id),
                token_id=str(self.token_id),
            ),
            _make_token(
                issuer="other-service",
                user_id=str(self.user_id),
                token_id=str(self.token_id),
            ),
            _make_token(
                user_id="not-a-uuid",
                token_id=str(self.token_id),
            ),
            _make_token(
                user_id=str(self.user_id),
                token_id=None,
            ),
            _make_token(
                user_id=str(self.user_id),
                token_id=str(self.token_id),
                roles="USER",
            ),
        ]
        with patch("chatbot.api.auth.get_settings", return_value=self.settings):
            for token in bad_tokens:
                with self.assertRaises(HTTPException) as ctx:
                    decode_token(token)
                self.assertEqual(ctx.exception.status_code, 401)
                self.assertEqual(ctx.exception.headers, {"WWW-Authenticate": "Bearer"})


class AuthDependencyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.user_id = uuid.uuid4()
        self.token_id = uuid.uuid4()
        self.settings = SimpleNamespace(
            auth_jwt_secret_base64=SecretStr(_SECRET_B64),
            auth_jwt_issuer=_ISSUER,
        )

    async def test_get_current_user_missing_credentials(self) -> None:
        with self.assertRaises(HTTPException) as ctx:
            await get_current_user(credentials=None, db=AsyncMock())
        self.assertEqual(ctx.exception.status_code, 401)
        self.assertEqual(ctx.exception.headers, {"WWW-Authenticate": "Bearer"})

    async def test_get_current_user_success(self) -> None:
        token = _make_token(user_id=str(self.user_id), token_id=str(self.token_id))
        creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)
        db = AsyncMock()
        db.scalar.return_value = None
        result = MagicMock()
        result.first.return_value = SimpleNamespace(id=self.user_id, username="alice")
        db.execute.return_value = result

        with patch("chatbot.api.auth.get_settings", return_value=self.settings):
            current_user = await get_current_user(credentials=creds, db=db)

        self.assertEqual(
            current_user,
            CurrentUser(
                id=self.user_id,
                username="alice",
                token_id=self.token_id,
                roles=("USER",),
            ),
        )

    async def test_get_current_user_revoked_token(self) -> None:
        token = _make_token(user_id=str(self.user_id), token_id=str(self.token_id))
        creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)
        db = AsyncMock()
        db.scalar.return_value = self.token_id

        with patch("chatbot.api.auth.get_settings", return_value=self.settings):
            with self.assertRaises(HTTPException) as ctx:
                await get_current_user(credentials=creds, db=db)
        self.assertEqual(ctx.exception.status_code, 401)

    async def test_get_current_user_missing_user_row(self) -> None:
        token = _make_token(user_id=str(self.user_id), token_id=str(self.token_id))
        creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)
        db = AsyncMock()
        db.scalar.return_value = None
        result = MagicMock()
        result.first.return_value = None
        db.execute.return_value = result

        with patch("chatbot.api.auth.get_settings", return_value=self.settings):
            with self.assertRaises(HTTPException) as ctx:
                await get_current_user(credentials=creds, db=db)
        self.assertEqual(ctx.exception.status_code, 401)

    def test_require_roles(self) -> None:
        admin_only = require_roles("ADMIN")
        admin_user = CurrentUser(
            id=self.user_id,
            username="admin",
            token_id=self.token_id,
            roles=("ADMIN",),
        )
        normal_user = CurrentUser(
            id=self.user_id,
            username="alice",
            token_id=self.token_id,
            roles=("USER",),
        )

        self.assertEqual(admin_only(admin_user), admin_user)
        with self.assertRaises(HTTPException) as ctx:
            admin_only(normal_user)
        self.assertEqual(ctx.exception.status_code, 403)


if __name__ == "__main__":
    unittest.main()
