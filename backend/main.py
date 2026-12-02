"""KRYVEX FastAPI application factory (Phases 4–12)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.requests import Request
from starlette.responses import Response

from backend.api.routes import (
    achievements,
    admin,
    admin_boss,
    auth,
    boss,
    bot_webhook,
    checkin,
    earning,
    health,
    leaderboard,
    profile,
    referrals,
    social,
    taps,
    tasks,
    ton,
    transactions,
)
from backend.core.config import get_settings
from backend.db.session import get_engine, get_sessionmaker

PROJECT_ROOT = Path(__file__).resolve().parents[1]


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
        version="0.12.0",
        description=(
            "Telegram Mini App backend for KRYVEX. Phases 4–12 provide health "
            "checks, Telegram initData authentication, tap-to-earn, automatic "
            "hourly earning, daily check-in and tasks, social verification, "
            "referrals, leaderboards, a mobile admin dashboard, and the official "
            "Telegram bot webhook."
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
        expose_headers=["Retry-After", "X-Retry-After-Ms"],
    )

    @app.middleware("http")
    async def security_headers(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        path = request.url.path
        if path.startswith("/api/"):
            # Balances / energy must never come from a cache.
            response.headers.setdefault("Cache-Control", "no-store")
        elif "Cache-Control" not in response.headers:
            content_type = response.headers.get("content-type", "")
            if any(kind in content_type for kind in ("text/html", "javascript", "text/css")):
                # Telegram's WebView otherwise keeps running stale app code after a
                # deploy; "no-cache" revalidates via ETag (cheap 304s).
                response.headers["Cache-Control"] = "no-cache"
        return response

    app.include_router(health.router, prefix="/api/v1")
    app.include_router(auth.router, prefix="/api/v1")
    app.include_router(taps.router, prefix="/api/v1")
    app.include_router(transactions.router, prefix="/api/v1")
    app.include_router(earning.router, prefix="/api/v1")
    app.include_router(checkin.router, prefix="/api/v1")
    app.include_router(tasks.router, prefix="/api/v1")
    app.include_router(social.router, prefix="/api/v1")
    app.include_router(referrals.router, prefix="/api/v1")
    app.include_router(leaderboard.router, prefix="/api/v1")
    app.include_router(profile.router, prefix="/api/v1")
    app.include_router(admin.router, prefix="/api/v1")
    app.include_router(admin_boss.router, prefix="/api/v1")
    app.include_router(boss.router, prefix="/api/v1")
    app.include_router(achievements.router, prefix="/api/v1")
    app.include_router(bot_webhook.router, prefix="/api/v1")
    app.include_router(ton.router, prefix="/api/v1")

    admin_dir = PROJECT_ROOT / "admin"
    frontend_dir = PROJECT_ROOT / "frontend"
    promo_index = frontend_dir / "promo" / "index.html"

    # Serve /promo and /promo/ as 200 HTML so Telegram/X/WhatsApp link
    # previews do not depend on the StaticFiles trailing-slash redirect.
    # CSS, og.png and other promo assets are still served by the frontend mount.
    if promo_index.is_file():
        @app.get("/promo", include_in_schema=False)
        @app.get("/promo/", include_in_schema=False)
        async def promo_landing_page() -> FileResponse:
            return FileResponse(promo_index, media_type="text/html; charset=utf-8")

    @app.get("/tonconnect-manifest.json", include_in_schema=False)
    async def tonconnect_manifest(request: Request) -> JSONResponse:
        """TON Connect app manifest. Wallets fetch it cross-origin, so CORS is open."""
        base = settings.mini_app_url() or str(request.base_url)
        base = base.rstrip("/")
        manifest = {
            "url": base,
            "name": "KRYVEX",
            "iconUrl": f"{base}/assets/tonconnect-icon.png",
        }
        return JSONResponse(
            manifest,
            headers={
                "Access-Control-Allow-Origin": "*",
                "Cache-Control": "public, max-age=300",
            },
        )

    if admin_dir.is_dir():
        app.mount("/admin", StaticFiles(directory=admin_dir, html=True), name="admin")
    if frontend_dir.is_dir():
        app.mount("/", StaticFiles(directory=frontend_dir, html=True), name="frontend")
    return app


app = create_app()
