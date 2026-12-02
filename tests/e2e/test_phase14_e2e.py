"""Phase 14 end-to-end tests against a real local uvicorn HTTP server.

The suite talks to PostgreSQL over real HTTP (`httpx`), not FastAPI's TestClient.
Outbound Telegram Bot API sends are stubbed so the webhook path does not hang
on api.telegram.org while still recording /start events in the database.
"""

from __future__ import annotations

import os
import socket
import subprocess
import threading
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from backend.core.config import clear_settings_cache
from backend.core.rate_limit import (
    reset_admin_login_rate_limiter,
    reset_auth_rate_limiter,
)
from backend.db.create_admin import upsert_admin
from backend.db.session import get_sessionmaker
from tests.backend.telegram_helpers import build_init_data, sample_user

ROOT = Path(__file__).resolve().parents[2]
WEBHOOK = "/api/v1/bot/webhook"
SECRET_HEADER = "X-Telegram-Bot-Api-Secret-Token"
TEST_SECRET = "kryvex-test-webhook-secret-not-real"
ADMIN_LOGIN = "/api/v1/admin/login"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _batch() -> str:
    return f"e2e-{uuid.uuid4().hex}"


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _wait_for_health(base_url: str, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    last_error = ""
    while time.time() < deadline:
        try:
            response = httpx.get(f"{base_url}/api/v1/health", timeout=2.0)
            if response.status_code == 200:
                return
            last_error = f"HTTP {response.status_code} {response.text}"
        except Exception as exc:  # noqa: BLE001
            last_error = str(exc)
        time.sleep(0.1)
    raise RuntimeError(f"uvicorn did not become healthy at {base_url}: {last_error}")


# Test-only placeholders used by the e2e server fixture. These are not real secrets.
_E2E_ENV = {
    "TELEGRAM_BOT_TOKEN": "kryvex-test-bot-token-phase4-not-real",
    "JWT_SECRET_KEY": "kryvex-phase4-test-jwt-secret-key-do-not-use-in-production",
    "JWT_ALGORITHM": "HS256",
    "JWT_EXPIRE_MINUTES": "1440",
    "TELEGRAM_AUTH_MAX_AGE_SECONDS": "300",
    "RATE_LIMIT_AUTH_PER_MINUTE": "20",
    "RATE_LIMIT_ADMIN_LOGIN_PER_MINUTE": "10",
    "ADMIN_JWT_EXPIRE_MINUTES": "480",
    "TELEGRAM_WEBHOOK_SECRET": "kryvex-test-webhook-secret-not-real",
    "MINI_APP_URL": "https://kryvex.example/app",
}


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    """Boot a real uvicorn HTTP server in-process on a free local port."""
    import uvicorn

    from backend.main import create_app
    from bot import bot as bot_module

    def _fake_send(token: str, chat_id: int, text: str, reply_markup=None, **kwargs):
        return {"ok": True, "result": {"message_id": 1, "chat": {"id": chat_id}}}

    previous_env = {key: os.environ.get(key) for key in _E2E_ENV}
    os.environ.update(_E2E_ENV)
    # Leave TELEGRAM_CHANNEL_ID unchanged so collection of this module cannot
    # alter Phase 8 "unconfigured channel" tests in the same pytest process.

    original_send = bot_module.send_telegram_message
    bot_module.send_telegram_message = _fake_send  # type: ignore[assignment]
    clear_settings_cache()
    reset_auth_rate_limiter()
    reset_admin_login_rate_limiter()

    port = _free_port()
    app = create_app()
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        access_log=False,
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, name="kryvex-e2e-uvicorn", daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.time() + 15
        while not server.started and thread.is_alive() and time.time() < deadline:
            time.sleep(0.05)
        if not server.started:
            raise RuntimeError("uvicorn thread failed to start.")
        _wait_for_health(url)
        yield url
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        bot_module.send_telegram_message = original_send
        for key, value in previous_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        clear_settings_cache()
        reset_auth_rate_limiter()
        reset_admin_login_rate_limiter()


@pytest.fixture(scope="module")
def http(base_url: str) -> Iterator[httpx.Client]:
    with httpx.Client(base_url=base_url, timeout=20.0, follow_redirects=True) as client:
        yield client


def _start_update(telegram_id: int, text: str, username: str) -> dict:
    return {
        "update_id": telegram_id,
        "message": {
            "message_id": 1,
            "text": text,
            "from": {
                "id": telegram_id,
                "is_bot": False,
                "username": username,
                "first_name": "E2E",
                "last_name": "Player",
            },
            "chat": {"id": telegram_id, "type": "private"},
        },
    }


def _login_user(http: httpx.Client, telegram_id: int, *, start_param: str | None = None, username: str | None = None) -> dict:
    extra = {"start_param": start_param} if start_param else None
    user = sample_user(telegram_id, username=username or f"user_{telegram_id}")
    response = http.post(
        "/api/v1/auth/telegram",
        json={"init_data": build_init_data(user, extra=extra)},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    return {
        "token": body["access_token"],
        "headers": _auth_header(body["access_token"]),
        "user": body["user"],
        "balance": body["balance"],
        "telegram_id": telegram_id,
    }


def test_deployment_artifacts_and_idempotent_admin() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text()
    assert "python:3.12-slim" in dockerfile
    for fragment in (
        "requirements.txt",
        "backend/",
        "bot/",
        "migrations/",
        "frontend/",
        "admin/",
        "alembic.ini",
        "docker-entrypoint.sh",
    ):
        assert fragment in dockerfile
    # The unused root assets/ duplicate was removed; images ship with frontend/ and admin/.
    assert "COPY assets/" not in dockerfile
    assert "--proxy-headers" in (ROOT / "docker-entrypoint.sh").read_text()

    entrypoint = ROOT / "docker-entrypoint.sh"
    assert entrypoint.stat().st_mode & 0o111, "docker-entrypoint.sh must be executable"
    checked = subprocess.run(
        ["bash", "-n", str(entrypoint)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert checked.returncode == 0, checked.stderr
    script = entrypoint.read_text()
    assert "alembic upgrade head" in script
    assert "python -m backend.db.seed" in script
    assert "python -m backend.db.create_admin" in script
    assert "ADMIN_USERNAME" in script and "ADMIN_PASSWORD" in script
    assert 'exec uvicorn backend.main:app --host 0.0.0.0 --port' in script

    ignore = (ROOT / ".dockerignore").read_text()
    for name in (".git", ".venv", "node_modules", "preview-shots", "tests", ".env", "__pycache__", ".pgdata"):
        assert name in ignore

    blueprint = (ROOT / "render.yaml").read_text()
    assert "plan: free" in blueprint
    assert "healthCheckPath: /api/v1/health" in blueprint
    assert "runtime: docker" in blueprint
    assert "branch: main" in blueprint
    for key in (
        "DATABASE_URL",
        "TELEGRAM_BOT_TOKEN",
        "TELEGRAM_BOT_USERNAME",
        "TELEGRAM_CHANNEL_ID",
        "TELEGRAM_WEBHOOK_SECRET",
        "JWT_SECRET_KEY",
        "MINI_APP_URL",
        "CORS_ORIGINS",
        "ADMIN_USERNAME",
        "ADMIN_PASSWORD",
    ):
        assert key in blueprint
    assert "sync: false" in blueprint
    assert "generateValue: true" in blueprint
    assert "30 days" in blueprint or "30-day" in blueprint

    guide = ROOT / "docs" / "ANDROID_DEPLOYMENT_GUIDE.md"
    assert guide.is_file()
    guide_text = guide.read_text()
    assert "Termux" in guide_text
    assert "Neon" in guide_text and "Supabase" in guide_text
    assert "24/7 uptime is NOT guaranteed" in guide_text or "24/7 uptime is not guaranteed" in guide_text.lower()

    session = get_sessionmaker()()
    try:
        username = f"e2e_admin_upsert_{uuid.uuid4().hex[:8]}"
        first, created = upsert_admin(session, username=username, password="E2e-Passw0rd!", email=f"{username}@kryvex.test")
        session.commit()
        assert created is True
        admin_id = first.id
        second, created_again = upsert_admin(
            session,
            username=username,
            password="E2e-Passw0rd-Rotated!",
            email=f"{username}@kryvex.test",
        )
        session.commit()
        assert created_again is False
        assert second.id == admin_id
    finally:
        session.close()


def test_static_frontend_admin_and_health(http: httpx.Client) -> None:
    home = http.get("/")
    assert home.status_code == 200, home.text
    assert "text/html" in home.headers.get("content-type", "")
    assert "KRYVEX" in home.text

    mascot = http.get("/assets/kryvex-mascot.jpg")
    assert mascot.status_code == 200, mascot.text
    assert mascot.content[:3] == b"\xff\xd8\xff"
    assert "image" in mascot.headers.get("content-type", "")

    admin_page = http.get("/admin/")
    assert admin_page.status_code == 200, admin_page.text
    assert "text/html" in admin_page.headers.get("content-type", "")
    assert "KRYVEX" in admin_page.text

    admin_mascot = http.get("/admin/assets/kryvex-mascot.jpg")
    assert admin_mascot.status_code == 200, admin_mascot.text
    assert admin_mascot.content[:3] == b"\xff\xd8\xff"

    promo = http.get("/promo", follow_redirects=True)
    assert promo.status_code == 200, promo.text
    assert "text/html" in promo.headers.get("content-type", "")
    assert "Play on Telegram" in promo.text
    assert "https://t.me/KRYVEX147" in promo.text
    assert "in-app points, not cryptocurrency" in promo.text

    promo_css = http.get("/promo/styles.css")
    assert promo_css.status_code == 200, promo_css.text

    promo_og = http.get("/promo/og.png")
    assert promo_og.status_code == 200
    assert promo_og.content[:8] == b"\x89PNG\r\n\x1a\n"

    health = http.get("/api/v1/health")
    assert health.status_code == 200, health.text
    body = health.json()
    assert body["status"] == "ok"
    assert body["database"] == "connected"


def test_phase14_full_player_and_admin_journey(http: httpx.Client, base_url: str) -> None:
    user_a_tg = 1_700_000_000 + int(uuid.uuid4().int % 80_000_000)
    user_b_tg = user_a_tg + 1
    admin_username = f"e2e_admin_{uuid.uuid4().hex[:8]}"
    admin_password = "E2e-Admin-Passw0rd!"

    session = get_sessionmaker()()
    try:
        upsert_admin(
            session,
            username=admin_username,
            password=admin_password,
            email=f"{admin_username}@kryvex.test",
            role="admin",
        )
        session.commit()
    finally:
        session.close()

    # User A joins via the official bot webhook /start.
    start = http.post(
        WEBHOOK,
        json=_start_update(user_a_tg, "/start", "e2e_user_a"),
        headers={SECRET_HEADER: TEST_SECRET},
    )
    assert start.status_code == 200, start.text
    start_body = start.json()
    assert start_body["ok"] is True
    assert start_body["result"]["handled"] is True
    assert start_body["result"]["created"] is True
    assert start_body["result"]["telegram_id"] == user_a_tg

    # User A logs into the Mini App with valid HMAC-SHA256 initData.
    player_a = _login_user(http, user_a_tg, username="e2e_user_a")
    headers_a = player_a["headers"]
    assert player_a["user"]["telegram_id"] == user_a_tg
    referral_code = player_a["user"]["referral_code"]
    assert referral_code

    # Energy-based taps with no default cooldown: rapid taps are accepted and
    # each consumes exactly 1 energy.
    first_tap = http.post(
        "/api/v1/taps",
        headers=headers_a,
        json={"tap_count": 1, "client_batch_id": _batch()},
    )
    assert first_tap.status_code == 200, first_tap.text
    assert first_tap.json()["accepted"] is True
    assert first_tap.json()["points_awarded"] == 1
    assert first_tap.json()["current_points"] == 1

    burst = http.post(
        "/api/v1/taps",
        headers=headers_a,
        json={"tap_count": 1, "client_batch_id": _batch()},
    )
    assert burst.status_code == 200, burst.text
    assert burst.json()["current_points"] == 2
    assert burst.json()["current_energy"] == 998
    assert burst.json()["max_energy"] == 1000

    # Automatic hourly earning session starts and stays active.
    earning = http.post("/api/v1/earning/start", headers=headers_a)
    assert earning.status_code == 200, earning.text
    assert earning.json()["status"] == "active"
    assert earning.json()["session_id"] is not None
    status = http.get("/api/v1/earning/status", headers=headers_a)
    assert status.status_code == 200, status.text
    assert status.json()["status"] == "active"
    assert status.json()["hourly_rate"] == 100
    assert status.json()["max_hours"] == 8

    # Daily check-in awards 500 points once; a duplicate is blocked.
    checkin = http.post("/api/v1/checkin", headers=headers_a)
    assert checkin.status_code == 200, checkin.text
    assert checkin.json()["points_awarded"] == 500
    assert checkin.json()["current_points"] == 502
    duplicate_checkin = http.post("/api/v1/checkin", headers=headers_a)
    assert duplicate_checkin.status_code == 409, duplicate_checkin.text

    # Daily task claim (daily login).
    tasks = http.get("/api/v1/tasks", headers=headers_a)
    assert tasks.status_code == 200, tasks.text
    login_task = next(item for item in tasks.json()["items"] if item["slug"] == "daily-login")
    claimed_task = http.post(f"/api/v1/tasks/{login_task['id']}/claim", headers=headers_a)
    assert claimed_task.status_code == 200, claimed_task.text
    assert claimed_task.json()["points_awarded"] == 500
    assert claimed_task.json()["current_points"] == 1002

    # YouTube social task stays pending and never self-verifies.
    youtube = http.post(
        "/api/v1/social-tasks/youtube/submit",
        headers=headers_a,
        json={"proof_handle": "@e2e_fan", "note": "subscribed"},
    )
    assert youtube.status_code == 200, youtube.text
    assert youtube.json()["status"] == "pending_verification"
    assert youtube.json()["claimed"] is False
    assert youtube.json()["verified_at"] is None
    assert youtube.json()["current_points"] == 1002
    unverified = http.post("/api/v1/social-tasks/youtube/claim", headers=headers_a)
    assert unverified.status_code == 400, unverified.text
    assert "not been verified" in unverified.json()["detail"].lower()

    # Telegram social task verifies from the recorded /start, then claims once.
    telegram_submit = http.post("/api/v1/social-tasks/telegram/submit", headers=headers_a, json={})
    assert telegram_submit.status_code == 200, telegram_submit.text
    assert telegram_submit.json()["status"] == "verified"
    assert telegram_submit.json()["verified_at"] is not None
    assert telegram_submit.json()["current_points"] == 1002
    telegram_claim = http.post("/api/v1/social-tasks/telegram/claim", headers=headers_a)
    assert telegram_claim.status_code == 200, telegram_claim.text
    assert telegram_claim.json()["claimed"] is True
    assert telegram_claim.json()["points_awarded"] == 1000
    assert telegram_claim.json()["current_points"] == 2002
    telegram_dup = http.post("/api/v1/social-tasks/telegram/claim", headers=headers_a)
    assert telegram_dup.status_code == 409, telegram_dup.text

    # Admin logs in, approves the YouTube verification, and User A claims once.
    admin_login = http.post(
        ADMIN_LOGIN,
        json={"username": admin_username, "password": admin_password},
    )
    assert admin_login.status_code == 200, admin_login.text
    admin_headers = _auth_header(admin_login.json()["access_token"])

    pending = http.get(
        "/api/v1/admin/social-verifications",
        headers=admin_headers,
        params={"status": "pending_verification"},
    )
    assert pending.status_code == 200, pending.text
    youtube_row = next(
        item
        for item in pending.json()["items"]
        if item.get("platform") == "youtube" and item.get("user_id") == player_a["user"]["id"]
    )
    approved = http.post(
        f"/api/v1/admin/social-verifications/{youtube_row['id']}/review",
        headers=admin_headers,
        json={"decision": "approve"},
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "verified"

    youtube_claim = http.post("/api/v1/social-tasks/youtube/claim", headers=headers_a)
    assert youtube_claim.status_code == 200, youtube_claim.text
    assert youtube_claim.json()["claimed"] is True
    assert youtube_claim.json()["points_awarded"] == 1000
    assert youtube_claim.json()["current_points"] == 3002

    # Admin updates a game setting, exports the ledger, and reads audit logs.
    settings_before = http.get("/api/v1/admin/settings", headers=admin_headers)
    assert settings_before.status_code == 200, settings_before.text
    original_min_days = settings_before.json()["referral_min_active_days"]
    original_min_taps = settings_before.json()["referral_min_taps"]
    try:
        updated = http.patch(
            "/api/v1/admin/settings",
            headers=admin_headers,
            json={"referral_min_active_days": 1, "referral_min_taps": 1},
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["settings"]["referral_min_active_days"] == 1
        assert updated.json()["settings"]["referral_min_taps"] == 1

        export = http.get("/api/v1/admin/transactions/export", headers=admin_headers)
        assert export.status_code == 200, export.text
        assert "text/csv" in export.headers.get("content-type", "")
        assert export.content.decode("utf-8").splitlines()[0].startswith("id")

        audit = http.get("/api/v1/admin/audit-logs", headers=admin_headers)
        assert audit.status_code == 200, audit.text
        actions = [row["action"] for row in audit.json()["items"]]
        assert "update_settings" in actions
        assert any("social" in action or "review" in action or "approv" in action for action in actions)

        # User B signs up with User A's referral code and satisfies qualification.
        # The valid tap automatically evaluates the pending referral and credits
        # User A 2,000 points once.
        player_b = _login_user(
            http,
            user_b_tg,
            start_param=f"ref_{referral_code}",
            username="e2e_user_b",
        )
        assert player_b["user"]["id"] != player_a["user"]["id"]
        tap_b = http.post(
            "/api/v1/taps",
            headers=player_b["headers"],
            json={"tap_count": 1, "client_batch_id": _batch()},
        )
        assert tap_b.status_code == 200, tap_b.text

        me = http.get("/api/v1/auth/me", headers=headers_a)
        assert me.status_code == 200, me.text
        assert me.json()["balance"]["current_points"] == 5002
        assert me.json()["balance"]["total_earned"] == 5002

        evaluate = http.post("/api/v1/referrals/evaluate", headers=headers_a)
        assert evaluate.status_code == 200, evaluate.text
        ev_body = evaluate.json()
        assert ev_body["qualified_count"] >= 1
        assert ev_body["total_referral_rewards"] >= 2000
        # The bonus was already granted on User B's qualifying tap.
        assert ev_body["newly_rewarded"] == 0

        again = http.post("/api/v1/referrals/evaluate", headers=headers_a)
        assert again.status_code == 200, again.text
        assert again.json()["newly_rewarded"] == 0
        assert again.json()["qualified_count"] == ev_body["qualified_count"]
    finally:
        restore = http.patch(
            "/api/v1/admin/settings",
            headers=admin_headers,
            json={
                "referral_min_active_days": original_min_days,
                "referral_min_taps": original_min_taps,
            },
        )
        assert restore.status_code == 200, restore.text

    # Leaderboard and profile return accurate server-side data.
    for period in ("daily", "weekly", "all_time"):
        board = http.get("/api/v1/leaderboard", headers=headers_a, params={"period": period})
        assert board.status_code == 200, board.text
        body = board.json()
        assert body["period"] == period
        assert body["current_user_rank"] is not None
        usernames = [row.get("username") for row in body["entries"]]
        assert "e2e_user_a" in usernames
        assert body["current_user_rank"]["points"] == 5002

    profile = http.get("/api/v1/profile", headers=headers_a)
    assert profile.status_code == 200, profile.text
    profile_body = profile.json()
    assert profile_body["telegram_id"] == user_a_tg
    assert profile_body["username"] == "e2e_user_a"
    assert profile_body["current_points"] == 5002
    assert profile_body["total_earned"] == 5002
    assert profile_body["referral_stats"]["invited"] >= 1
    assert profile_body["referral_stats"]["qualified"] >= 1
    assert profile_body["checkin_history"]
    assert profile_body["checkin_history"][0]["points_awarded"] == 500
    titles = [item.get("title") or item.get("slug") or "" for item in profile_body["task_history"]]
    assert any("login" in str(title).lower() for title in titles)
