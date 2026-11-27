"""Admin authentication, password hashing, admin JWTs, and audit logging.

Passwords are hashed with the standard-library `hashlib.scrypt` plus a
per-user random salt. No extra native password-hashing dependencies are used.
Admin JWTs are signed separately (`typ="admin"`) and cannot be used as user tokens.
"""

from __future__ import annotations

import hashlib
import hmac
import os
from base64 import b64decode, b64encode
from datetime import datetime, timedelta, timezone
from typing import Any

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from backend.api.deps import get_db
from backend.core.config import Settings, get_settings
from backend.core.security import TokenError
from backend.db.models import AdminAuditLog, AdminUser

# Moderate interactive scrypt parameters (stdlib, no extra deps).
_SCRYPT_N = 2**14
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32
_SALT_BYTES = 16

admin_bearer_scheme = HTTPBearer(auto_error=False)


def hash_password(password: str) -> str:
    """Hash a password with scrypt and a unique random salt."""
    if not isinstance(password, str) or len(password) < 8:
        raise ValueError("Admin password must be at least 8 characters.")
    salt = os.urandom(_SALT_BYTES)
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_SCRYPT_DKLEN,
    )
    return "$".join(
        [
            "scrypt",
            str(_SCRYPT_N),
            str(_SCRYPT_R),
            str(_SCRYPT_P),
            b64encode(salt).decode("ascii"),
            b64encode(derived).decode("ascii"),
        ]
    )


def verify_password(password: str, stored_hash: str) -> bool:
    """Return True when `password` matches a `hash_password` digest."""
    if not password or not stored_hash:
        return False
    try:
        algo, n_raw, r_raw, p_raw, salt_b64, digest_b64 = stored_hash.split("$")
        if algo != "scrypt":
            return False
        salt = b64decode(salt_b64.encode("ascii"))
        expected = b64decode(digest_b64.encode("ascii"))
        derived = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=int(n_raw),
            r=int(r_raw),
            p=int(p_raw),
            dklen=len(expected),
        )
        return hmac.compare_digest(derived, expected)
    except (ValueError, TypeError, OSError):
        return False


def create_admin_token(
    admin_id: int,
    role: str,
    *,
    settings: Settings | None = None,
    now: datetime | None = None,
) -> str:
    """Create a signed admin JWT (`typ="admin"`)."""
    cfg = settings or get_settings()
    issued_at = now or datetime.now(timezone.utc)
    if issued_at.tzinfo is None:
        issued_at = issued_at.replace(tzinfo=timezone.utc)
    expires_at = issued_at + timedelta(minutes=cfg.ADMIN_JWT_EXPIRE_MINUTES)
    payload = {
        "sub": str(admin_id),
        "role": role,
        "iat": int(issued_at.timestamp()),
        "exp": expires_at,
        "typ": "admin",
    }
    return jwt.encode(payload, cfg.require_admin_secret(), algorithm=cfg.JWT_ALGORITHM)


def decode_admin_token(
    token: str,
    *,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Verify an admin JWT and return its claims."""
    if not (token or "").strip():
        raise TokenError("Access token is missing.")
    cfg = settings or get_settings()
    try:
        payload = jwt.decode(
            token,
            cfg.require_admin_secret(),
            algorithms=[cfg.JWT_ALGORITHM],
        )
    except jwt.ExpiredSignatureError as exc:
        raise TokenError("Access token has expired.") from exc
    except jwt.InvalidTokenError as exc:
        raise TokenError("Access token is invalid.") from exc

    if payload.get("typ") != "admin":
        raise TokenError("Access token type is not accepted.")
    subject = payload.get("sub")
    if subject is None:
        raise TokenError("Access token is missing the subject claim.")
    try:
        payload["sub"] = str(int(subject))
    except (TypeError, ValueError) as exc:
        raise TokenError("Access token subject is invalid.") from exc
    return payload


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_current_admin(
    credentials: HTTPAuthorizationCredentials | None = Depends(admin_bearer_scheme),
    db: Session = Depends(get_db, scope="function"),
) -> AdminUser:
    """Verify the admin Bearer JWT and load an active admin user."""
    if (
        credentials is None
        or credentials.scheme.lower() != "bearer"
        or not credentials.credentials
    ):
        raise _unauthorized("Admin authentication required.")

    try:
        payload = decode_admin_token(credentials.credentials)
    except TokenError as exc:
        raise _unauthorized(str(exc)) from exc

    try:
        admin_id = int(payload["sub"])
    except (KeyError, TypeError, ValueError) as exc:
        raise _unauthorized("Access token is invalid.") from exc

    admin = db.get(AdminUser, admin_id)
    if admin is None or not admin.is_active:
        raise _unauthorized("Admin account was not found or is inactive.")
    return admin


def client_ip(request: Request) -> str | None:
    if request.client and request.client.host:
        return request.client.host
    return None


def log_admin_action(
    db: Session,
    admin_id: int,
    action: str,
    target_type: str,
    target_id: str | int | None = None,
    details: dict[str, Any] | None = None,
    ip_address: str | None = None,
) -> AdminAuditLog:
    """Append an immutable row to `admin_audit_logs`."""
    row = AdminAuditLog(
        admin_user_id=admin_id,
        action=action,
        target_type=target_type,
        target_id=None if target_id is None else str(target_id),
        details=details or {},
        ip_address=ip_address,
    )
    db.add(row)
    db.flush()
    return row
