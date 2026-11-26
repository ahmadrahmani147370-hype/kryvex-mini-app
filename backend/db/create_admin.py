"""Create or rotate a KRYVEX admin user without hardcoding passwords.

Usage:

    python -m backend.db.create_admin --username alice --password '...' --email alice@example.com

Environment variables ADMIN_USERNAME, ADMIN_PASSWORD, and ADMIN_EMAIL are
used when the matching CLI flag is omitted. The password is never printed.
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.core.admin_auth import hash_password
from backend.db.models import AdminUser
from backend.db.session import session_scope


def upsert_admin(
    session: Session,
    *,
    username: str,
    password: str,
    email: str | None = None,
    role: str = "admin",
) -> tuple[AdminUser, bool]:
    """Create an admin user or rotate the password of an existing username.

    Returns ``(admin, created)``.
    """
    cleaned_username = (username or "").strip()
    if not cleaned_username:
        raise ValueError("Admin username is required.")
    cleaned_email = (email or "").strip() or None
    password_hash = hash_password(password)
    now = datetime.now(timezone.utc)

    existing = session.execute(
        select(AdminUser).where(AdminUser.username == cleaned_username)
    ).scalar_one_or_none()
    if existing is None:
        admin = AdminUser(
            username=cleaned_username,
            email=cleaned_email,
            password_hash=password_hash,
            role=role,
            is_active=True,
            updated_at=now,
        )
        session.add(admin)
        session.flush()
        return admin, True

    existing.password_hash = password_hash
    if cleaned_email is not None:
        existing.email = cleaned_email
    existing.role = role
    existing.is_active = True
    existing.updated_at = now
    session.flush()
    return existing, False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Create or rotate a KRYVEX admin user.")
    parser.add_argument("--username", default=os.environ.get("ADMIN_USERNAME", ""))
    parser.add_argument("--password", default=os.environ.get("ADMIN_PASSWORD", ""))
    parser.add_argument("--email", default=os.environ.get("ADMIN_EMAIL", ""))
    parser.add_argument(
        "--role",
        default="admin",
        choices=("superadmin", "admin", "moderator"),
    )
    args = parser.parse_args(argv)

    if not args.username or not args.password:
        print(
            "ADMIN_USERNAME / --username and ADMIN_PASSWORD / --password are required.",
            file=sys.stderr,
        )
        return 2

    try:
        with session_scope() as session:
            admin, created = upsert_admin(
                session,
                username=args.username,
                password=args.password,
                email=args.email,
                role=args.role,
            )
            admin_id = admin.id
            username = admin.username
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    verb = "Created" if created else "Updated"
    print(f"{verb} admin '{username}' (id={admin_id}). The password was not printed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
