"""Create (or reuse) a demo user directly in the shared PostgreSQL database.

Usage (from ChatBot/):
    uv run python scripts/create_demo_user.py
    uv run python scripts/create_demo_user.py --username alice --email alice@example.com
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import sys
import uuid

from sqlalchemy import create_engine, text

from chatbot.core.config import get_settings


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Create or reuse a demo user in the shared PostgreSQL users table."
    )
    parser.add_argument("--username", default="demo", help="Demo username (default: demo)")
    parser.add_argument(
        "--email",
        default=None,
        help="Demo email (default: <username>@example.com)",
    )
    parser.add_argument("--full-name", default="Demo User", help="Full name")
    parser.add_argument(
        "--role",
        default="USER",
        help="Role name from roles table to assign (default: USER)",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    username = args.username.strip()
    if not username:
        print("Error: --username cannot be empty", file=sys.stderr)
        return 1
    email = (args.email or f"{username}@example.com").strip().lower()
    role_name = args.role.strip().upper()

    settings = get_settings()
    engine = create_engine(settings.database_url)

    try:
        with engine.begin() as conn:
            existing = conn.execute(
                text(
                    """
                    SELECT id, username, email
                    FROM users
                    WHERE lower(username) = lower(:username)
                       OR lower(email) = lower(:email)
                    LIMIT 1
                    """
                ),
                {"username": username, "email": email},
            ).mappings().first()

            if existing is not None:
                user_id = existing["id"]
                actual_username = existing["username"]
                actual_email = existing["email"]
                created = False
            else:
                user_id = uuid.uuid4()
                actual_username = username
                actual_email = email
                now = datetime.now(timezone.utc)
                conn.execute(
                    text(
                        """
                        INSERT INTO users (
                            id, username, email, full_name, password_hash, create_at, update_at
                        )
                        VALUES (
                            :id, :username, :email, :full_name, :password_hash, :now, :now
                        )
                        """
                    ),
                    {
                        "id": user_id,
                        "username": actual_username,
                        "email": actual_email,
                        "full_name": args.full_name,
                        # Non-bcrypt placeholder: demo account is for JWT dev scripts only.
                        "password_hash": "!demo-script-user-no-password-login",
                        "now": now,
                    },
                )
                created = True

            role_id = conn.execute(
                text("SELECT id FROM roles WHERE upper(name) = :role_name LIMIT 1"),
                {"role_name": role_name},
            ).scalar_one_or_none()
            if role_id is not None:
                conn.execute(
                    text(
                        """
                        INSERT INTO user_role (user_id, role_id)
                        VALUES (:user_id, :role_id)
                        ON CONFLICT (user_id, role_id) DO NOTHING
                        """
                    ),
                    {"user_id": user_id, "role_id": role_id},
                )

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
                    {"user_id": user_id},
                ).scalars()
            )
    finally:
        engine.dispose()

    status_label = "Created demo user" if created else "Reused existing user"
    print(f"{status_label}:")
    print(f"  id:       {user_id}")
    print(f"  username: {actual_username}")
    print(f"  email:    {actual_email}")
    print(f"  roles:    {', '.join(roles) if roles else '(none)'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
