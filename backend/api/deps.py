"""Shared FastAPI dependencies: database sessions and the current user."""

from __future__ import annotations

from collections.abc import Iterator

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from backend.core.security import TokenError, decode_access_token
from backend.db.models import Balance, User
from backend.db.session import get_sessionmaker

bearer_scheme = HTTPBearer(auto_error=False)


def get_db(request: Request) -> Iterator[Session]:
    """Yield a SQLAlchemy session and commit on success.

    Routes must declare this with ``Depends(get_db, scope="function")`` so the
    commit runs *before* the response is sent. With FastAPI's default
    ("request") scope the code after ``yield`` runs after the client already
    received the response, which let the Mini App see a balance that was not
    committed yet (and a failed commit would have reported points that were
    never saved).
    """
    factory = getattr(request.app.state, "sessionmaker", None) or get_sessionmaker()
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db, scope="function"),
) -> User:
    """Verify the Bearer JWT, load the user from PostgreSQL, and block banned/suspended accounts."""
    if (
        credentials is None
        or credentials.scheme.lower() != "bearer"
        or not credentials.credentials
    ):
        raise _unauthorized("Authentication required.")

    try:
        payload = decode_access_token(credentials.credentials)
    except TokenError as exc:
        raise _unauthorized(str(exc)) from exc

    try:
        user_id = int(payload["sub"])
    except (KeyError, TypeError, ValueError) as exc:
        raise _unauthorized("Access token is invalid.") from exc

    user = db.get(User, user_id)
    if user is None:
        raise _unauthorized("User not found.")
    if user.status in {"banned", "suspended"}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"This account is {user.status}.",
        )
    return user


def get_user_balance(db: Session, user: User) -> Balance:
    balance = db.get(Balance, user.id)
    if balance is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="User balance is missing.",
        )
    return balance
