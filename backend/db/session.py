"""Engine and session helpers.

Reads DATABASE_URL from the environment (or a local .env file).
Accepts postgresql://, postgres://, and postgresql+psycopg:// URLs.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env")


def normalize_database_url(url: str) -> str:
    """Normalize a Postgres URL to the SQLAlchemy psycopg (v3) dialect."""
    cleaned = url.strip()
    if cleaned.startswith("postgres://"):
        cleaned = "postgresql://" + cleaned[len("postgres://") :]
    if cleaned.startswith("postgresql://"):
        cleaned = "postgresql+psycopg://" + cleaned[len("postgresql://") :]
    return cleaned


def get_database_url() -> str:
    raw = os.environ.get("DATABASE_URL", "").strip()
    if not raw:
        raise RuntimeError(
            "DATABASE_URL is not set. Copy .env.example to .env and provide a "
            "PostgreSQL URL, or export DATABASE_URL in your shell."
        )
    return normalize_database_url(raw)


def get_engine(**kwargs) -> Engine:
    """Create an engine with pool_pre_ping enabled."""
    return create_engine(
        get_database_url(),
        pool_pre_ping=True,
        future=True,
        **kwargs,
    )


def get_sessionmaker(engine: Engine | None = None) -> sessionmaker[Session]:
    bind = engine or get_engine()
    return sessionmaker(
        bind=bind,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        future=True,
    )


@contextmanager
def session_scope(session_factory: sessionmaker[Session] | None = None) -> Iterator[Session]:
    """Provide a transactional scope around a series of operations."""
    factory = session_factory or get_sessionmaker()
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
