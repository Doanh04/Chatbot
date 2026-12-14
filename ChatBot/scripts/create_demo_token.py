"""Generate an HS256 JWT for a user in the shared PostgreSQL database.

Usage (from ChatBot/):
    uv run python scripts/create_demo_token.py
    uv run python scripts/create_demo_token.py --username alice --ttl-minutes 120
    uv run python scripts/create_demo_token.py --raw
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import sys
import uuid

import jwt
from sqlalchemy import create_engine, text

from chatbot.core.config import get_jwt_secret, get_settings


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate a valid HS256 Bearer JWT for an existing user."
    )
    parser.add_argument(
        "--username",
        default="demo",
        help="Username to look up in users table (default: demo)",
    )
    parser.add_argument(
        "--user-id",
        default=None,
        help="Optional UUID of the user (overrides --username)",
    )
    parser.add_argument(
        "--ttl-minutes",
        type=int,
        default=60,
        help="Token lifetime in minutes (default: 60)",
    )
    parser.add_argument(
        "--raw",
        action="store_true",
        help="Print only the raw JWT string",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.ttl_minutes <= 0:
        print("Error: --ttl-minutes must be positive", file=sys.stderr)
        return 1

    settings = get_settings()
    secret = get_jwt_secret()
    engine = create_engine(settings.database_url)

    try:
        with engine.connect() as conn:
            if args.user_id:
                try:
                    lookup_id = uuid.UUID(args.user_id)
                except ValueError:
                    print("Error: --user-id must be a valid UUID", file=sys.stderr)
                    return 1
                user_row = conn.execute(
                    text("SELECT id, username, email FROM users WHERE id = :id LIMIT 1"),
                    {"id": lookup_id},
                ).mappings().first()
            else:
                user_row = conn.execute(
                    text(
                        """
                        SELECT id, username, email
                        FROM users
                        WHERE lower(username) = lower(:username)
                        LIMIT 1
                        """
                    ),
                    {"username": args.username.strip()},
                ).mappings().first()

            if user_row is None:
                target = args.user_id or args.username
                print(
                    f"Error: user '{target}' not found. Run scripts/create_demo_user.py first.",
                    file=sys.stderr,
                )
                return 1

            roles = list(
                conn.execute(
                    text(
                        """
                        SELECT r.name
                        FROM roles r
                        JOIN user_role ur ON ur.role_id = r.id
                        WHERE ur.user_id = :user_id
                        ORDER BY r.name
                        """
                    ),
                    {"user_id": user_row["id"]},
                ).scalars()
            )
    finally:
        engine.dispose()

    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(minutes=args.ttl_minutes)
    payload = {
        "iss": settings.auth_jwt_issuer,
        "sub": str(user_row["id"]),
        "jti": str(uuid.uuid4()),
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
        "roles": roles or ["USER"],
    }
    token = jwt.encode(payload, secret, algorithm="HS256")

    if args.raw:
        print(token)
        return 0

    print(f"User:       {user_row['username']} ({user_row['id']})")
    print(f"Roles:      {', '.join(payload['roles'])}")
    print(f"Expires at: {expires_at.isoformat()}")
    print("\nAccess Token (paste into Swagger Authorize):")
    print(token)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
