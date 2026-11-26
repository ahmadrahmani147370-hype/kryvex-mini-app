"""KRYVEX FastAPI application factory (Phase 4)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import Response

from backend.api.routes import auth, health
from backend.core.config import get_settings
from backend.db.session import get_engine, get_sessionmaker


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    engine = get_engine()
    app.state.engine = engine
    app.state.sessionmaker = get_sessionmaker(engine)
    try:
        yield
    finally:
        engine.dispose()


def create_app() -> FastAPI:
    """Build and configure the KRYVEX API application."""
    settings = get_settings()
    app = FastAPI(
        title="KRYVEX API",
        version="0.4.0",
        description=(
            "Telegram Mini App backend for KRYVEX. Phase 4 provides health "
            "checks, Telegram initData authentication, the current-user "
            "profile, and public game configuration."
        ),
        lifespan=lifespan,
    )

    origins = settings.cors_origin_list
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=bool(origins),
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def security_headers(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        return response

    app.include_router(health.router, prefix="/api/v1")
    app.include_router(auth.router, prefix="/api/v1")
    return app


app = create_app()
