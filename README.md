# KRYVEX Mini App

KRYVEX is a Telegram Mini App tap-to-earn game. This repository is being built in phases.

**GitHub repository:** https://github.com/ahmadrahmani147370-hype/kryvex-mini-app

**Current status:**

- Phase 1 — Branding and Frontend: **complete**
- Phase 2 — GitHub repository and initial push: **complete**
- Phase 3 — PostgreSQL database schema, Alembic migrations, and real database tests: **complete**
- Phase 4 — FastAPI backend and Telegram Mini App authentication: **complete**
- Phase 5 — Tap-to-Earn (energy-based, unlimited daily, no default cooldown): **complete**
- Phase 6 — Automatic hourly earning: **complete**
- Phase 7 — Daily check-in and tasks: **complete**
- Phase 8 — Social media tasks and official account URLs: **complete**
- Phase 9 — Referral system: **complete**
- Phase 10 — Leaderboard and user profile: **complete**
- Phase 11 — Mobile-friendly admin dashboard: **complete**
- Phase 12 — Official Telegram bot webhook and notifications: **complete**
- Phase 13 — Deployment blueprints, Dockerfile, and Android browser guide: **complete**
- Phase 14 — Final end-to-end integration testing: **complete**

The application is ready to deploy from an Android phone browser. There is **no live production URL yet** — that appears after the one-time Render + Neon/Supabase setup in [`docs/ANDROID_DEPLOYMENT_GUIDE.md`](docs/ANDROID_DEPLOYMENT_GUIDE.md). Free hosting does **not** guarantee 24/7 uptime.

## Branding

The official KRYVEX mascot is used everywhere as the game character:

- `frontend/assets/kryvex-mascot.jpg` (Mini App and promo page)
- `admin/assets/kryvex-mascot.jpg` (admin dashboard)

Palette: dark purple (`#140A24`, `#1B0F33`), royal purple (`#5B21B6`, `#7C3AED`), gold (`#F5B800`, `#FFD84D`), white, and black/navy (`#090714`, `#0F1226`).

## Phase 1 — what you can preview

A complete mobile-first frontend with all main game screens:

- **Home** — mascot tap-to-earn, balance, earning status, daily check-in (500 pts), task shortcuts. The Phase 1 preview still shows a local daily tap counter; Public config now uses the **energy-based tap system**: 1 point and 1 energy per tap, 1,000 max energy, +1 energy every 3 seconds, unlimited daily taps, no default cooldown (`tap_cooldown_ms = 0`, max 1,000 taps/minute).
- **Earn** — tap rules and automatic hourly earning (100 pts/hour, 8-hour cap)
- **Tasks** — daily missions (500–2,000 pt range) and official social task cards for YouTube, X, TikTok, and Telegram (`KRYVEX Bot`)
- **Friends** — referral UI (link activates once the Telegram bot username is configured in Phase 12)
- **Leaderboard** — Daily / Weekly / All-Time tabs with a server-data empty state
- **Profile & Transaction History** — preview ledger, stats, and the off-chain points disclaimer

The UI is clearly labeled **Phase 1 Preview — Backend connects in Phase 4**. It does **not** pretend to be live server data.

### Honest rules already enforced in the UI

- Official social URLs are not invented. Subscribe / Follow / Start Bot shows: *Official KRYVEX link will be added once configured*.
- Social Claim never marks a task Verified and never awards points.
- Friends and Leaderboard do not invent fake users.
- Game points are off-chain and have no guaranteed monetary value.
- Proposed future total supply shown in the profile footer: `1,000,000,000 KRYVEX`.

## Phase 2 — GitHub

The source lives in the public repository:

https://github.com/ahmadrahmani147370-hype/kryvex-mini-app

GitHub Actions runs:

- Phase 1 frontend tests on every push and pull request to `main` (`.github/workflows/frontend-tests.yml`)
- Phase 3 database tests against a real `postgres:16` service container (`.github/workflows/database-tests.yml`)
- Phase 3–14 database, API, and end-to-end tests against `postgres:16` (`.github/workflows/backend-tests.yml`)

GitHub Pages alone is **not** enough for the backend and database. Use the Render Free Docker web service plus a managed Neon or Supabase PostgreSQL database, as described in the Android guide.

## Phase 3 — PostgreSQL database layer

Phase 3 adds the complete database schema used by later game phases. There is **no FastAPI API, Telegram auth, bot, or admin dashboard** in this phase.

### Tables (15)

| Table | Purpose |
| --- | --- |
| `users` | Telegram identity, referral code, status |
| `balances` | Current points, total earned, total taps (one row per user) |
| `transactions` | Immutable points ledger (UPDATE/DELETE blocked by a trigger) |
| `taps` | Tap batches by calendar day |
| `earning_sessions` | Automatic hourly earning sessions (one active session per user) |
| `tasks` | Configurable daily / mission / social / custom tasks |
| `task_claims` | One claim per user, task, and period key |
| `social_accounts` | Official YouTube, X, TikTok, and Telegram accounts |
| `social_task_verifications` | Per-user verification status for social tasks |
| `referrals` | Referral qualification state (self-referrals forbidden) |
| `daily_checkins` | One check-in per user per calendar day |
| `fraud_scores` | Risk score 0–100 and review flag |
| `admin_users` | Dashboard operators (used from Phase 11) |
| `admin_audit_logs` | Immutable admin audit trail (UPDATE/DELETE blocked by a trigger) |
| `system_settings` | JSON configuration (tap limit, rewards, and honest product flags) |

Key protections already enforced in PostgreSQL:

- `SELECT ... FOR UPDATE` plus an idempotency key on every ledger credit (`backend/db/ledger.py`)
- Trigger `trg_transactions_immutable` and `trg_admin_audit_logs_immutable`
- Partial unique index `uq_earning_sessions_one_active_per_user` on `(user_id) WHERE status = 'active'`
- Unique `(user_id, checkin_date)` and `(user_id, task_id, claim_period_key)`
- `referrer_user_id != referred_user_id`

Official social `account_url` values are the owner-provided KRYVEX Bot links (YouTube, X, TikTok, and the Telegram channel). `bot_username` stays `NULL` until the official Telegram bot username is provided. Re-seeding fills `NULL` URLs but never overwrites later admin edits.

### Configure the database

1. Create a PostgreSQL database (local for development, managed for production later).
2. Copy `.env.example` to `.env` and set `DATABASE_URL`. Both of these forms work:

   ```
   DATABASE_URL=postgresql+psycopg://USER:PASSWORD@HOST:5432/DATABASE
   DATABASE_URL=postgresql://USER:PASSWORD@HOST:5432/DATABASE
   ```

   Never commit `.env` or real credentials.

3. Install Python dependencies (a virtual environment is recommended):

   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   ```

### Migration commands

From the project root, with `DATABASE_URL` set:

```bash
alembic upgrade head
alembic downgrade base
alembic upgrade head
```

The initial revision is `migrations/versions/0001_initial_kryvex_schema.py`.

### Seed command

After migrations have been applied:

```bash
python -m backend.db.seed
```

This is idempotent. It inserts default `system_settings`, default daily/mission `tasks` (500–2,000 points), and the four official `social_accounts` named **KRYVEX Bot** with the owner-provided account URLs. Existing non-NULL `account_url` values (including later admin edits) are left unchanged. The Telegram bot username stays `NULL` until it is provided.

### Database tests

The suite talks to a real PostgreSQL database (not SQLite):

```bash
pytest -v tests/database/
```

It covers all 15 core tables, seed idempotency (including the official KRYVEX social URLs), atomic ledger credits, duplicate idempotency keys, immutable ledger/audit triggers, duplicate check-in and task-claim rejection, the one-active-session index, social verification statuses, referral rules, fraud-score bounds, and admin/settings rows.

GitHub Actions starts `postgres:16`, runs the Alembic upgrade/downgrade/upgrade round-trip, seeds defaults, and then runs `pytest -v tests/database/`.

A managed production database is provisioned during the Android browser setup (Neon or Supabase free tier). This repository does not silently use a paid host.


## Phase 4 — FastAPI backend and Telegram authentication

Phase 4 adds a real FastAPI backend. The server verifies Telegram Mini App `initData` with HMAC-SHA256, issues JWT session tokens, and exposes public game settings from PostgreSQL.

### Endpoints

| Method | Path | Auth | Purpose |
| --- | --- | --- | --- |
| `GET` | `/api/v1/health` | none | Executes `SELECT 1` against PostgreSQL and returns `{status: ok, database: connected}` |
| `POST` | `/api/v1/auth/telegram` | rate limited | Verifies signed `initData`, registers or updates the user, and returns a JWT plus profile and balance |
| `GET` | `/api/v1/auth/me` | Bearer JWT | Returns the authenticated user's live PostgreSQL profile and balance |
| `GET` | `/api/v1/config/public` | none | Returns public game rules from `system_settings` |

`POST /api/v1/auth/telegram` accepts:

```json
{ "init_data": "<raw Telegram Web App initData string>" }
```

The backend never trusts a client-supplied `telegram_id` or `initDataUnsafe`. Only the signed `initData` string is used.

### Security measures

- Official Telegram Mini App HMAC-SHA256 verification (`secret_key = HMAC_SHA256("WebAppData", bot_token)`), with a constant-time `hmac.compare_digest` check
- `auth_date` freshness window (default 300 seconds; future timestamps more than 60 seconds ahead are rejected)
- HS256 JWTs with `sub`, `tg_id`, `iat`, `exp`, and `typ="user"`
- `banned` and `suspended` users receive `403 Forbidden` on both login and `/auth/me`
- Sliding-window auth rate limit (default 20 requests/minute) that returns `429` with a `Retry-After` header
- CORS allow-list from `CORS_ORIGINS` and security headers (`X-Content-Type-Options: nosniff`, `Referrer-Policy: strict-origin-when-cross-origin`)
- Required secrets (`TELEGRAM_BOT_TOKEN`, `JWT_SECRET_KEY`) are read from the environment and are never hardcoded

### Energy-based tap rule

The published gameplay rule is **unlimited daily taps limited by energy**, stored in `system_settings` (all admin-configurable):

- `tap_reward_points` (points per tap, API name `points_per_tap` / `tap_reward`): `1`
- `daily_tap_limit`: `null` (unlimited, no daily reset)
- `tap_cooldown_ms`: `0` (no cooldown; a positive value is enforced server-side)
- `max_taps_per_minute`: `1000`
- `max_energy`: `1000`
- `energy_per_tap`: `1`
- `energy_regen_seconds`: `3` (+1 energy every 3 seconds)
- `tapping_enabled`: `true`

Per-user state lives on `users` (`current_energy`, `max_energy`, `last_energy_update`, `last_valid_tap`, `total_valid_taps`, `total_tap_points`; Alembic `0004_energy_tap_system`). Regeneration is computed only from server UTC timestamps (`backend/services/energy.py`): whole units only, the fractional remainder is kept, and no time is banked once energy is full, so energy keeps regenerating while the Mini App is closed and device clocks have no effect.

These values are exposed by `GET /api/v1/config/public` and enforced by the Phase 5 tap endpoints.

### Configure and run the API

1. Copy `.env.example` to `.env` (never commit `.env`).
2. Set `DATABASE_URL`, a long random `JWT_SECRET_KEY`, and the official `TELEGRAM_BOT_TOKEN`.
3. Optionally set `CORS_ORIGINS` to the frontend origin (comma-separated if there are several).
4. Apply migrations and seed defaults if you have not already:

   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   alembic upgrade head
   python -m backend.db.seed
   ```

5. Start the API (no Termux or VPS is required for development):

   ```bash
   uvicorn backend.main:app --host 0.0.0.0 --port 8000
   ```

   Interactive docs are available at `http://127.0.0.1:8000/docs` while the server is running.

### Backend tests

```bash
pytest -v tests/database/ tests/backend/ tests/e2e/
```

The backend suite talks to a real PostgreSQL database and verifies Telegram HMAC login, the Phase 5–12 game APIs, and the earlier database protections. The Phase 14 suite boots a real local uvicorn server and walks a full player + admin journey over HTTP.

GitHub Actions starts `postgres:16`, applies Alembic migrations, seeds defaults, and runs `pytest -v tests/database/ tests/backend/ tests/e2e/`.


## Phases 5–8 — Gameplay APIs

Phases 5–8 add the live gameplay endpoints. All of them require a Bearer JWT from `POST /api/v1/auth/telegram`. Rewards are written only through the atomic points ledger (`credit_user_points`). No endpoint mutates `balances` directly.

### Phase 5 — Tap-to-Earn and transaction history

Unlimited daily taps limited by energy (no daily cap unless an admin sets a positive `daily_tap_limit`).

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/v1/taps/status` | Current points, total taps, taps today, daily limit (`null` when unlimited), cooldown, max taps/min, remaining cooldown, plus energy (`current_energy`, `max_energy`, `energy_per_tap`, `energy_regen_seconds`, `seconds_to_next_energy`, `tapping_enabled`, `total_valid_taps`, `total_tap_points`) |
| `POST` | `/api/v1/taps` | Submit `{"tap_count": 1..10, "client_batch_id": "..."}`. Each valid tap uses 1 energy and rewards 1 point; returns the new energy state |
| `GET` | `/api/v1/transactions` | Paginated immutable ledger (`limit`, `offset`, optional `tx_type`), newest first |

Server rules:

- Every tap is processed under a `SELECT ... FOR UPDATE` lock on the user row, so simultaneous requests can never create extra rewards or negative energy
- No energy left returns `429` with `{"detail": {"code": "energy_depleted", "current_energy", "max_energy", "seconds_to_next_energy", ...}}`; `tapping_enabled = false` returns `403` with code `tapping_disabled`
- If an admin sets `tap_cooldown_ms > 0`, faster bursts return `429` with `Retry-After` (default `0` = no cooldown)
- Exceeding `max_taps_per_minute` (default 1000) returns `429` with `Retry-After`
- Duplicate `client_batch_id` values are idempotent (`tap:{user_id}:{client_batch_id}`) and never double-credit
- Repeated cooldown or rate-limit violations raise `fraud_scores.score` and, at 50 or higher, set `requires_manual_review = true`. Users are **never** auto-banned on this evidence

### Phase 6 — Automatic hourly earning

Base rate 100 points per hour, maximum session 8 hours, no CPU mining. Accrual is computed from server UTC timestamps and continues while the Mini App is closed.

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/v1/earning/status` | `idle`, `active`, or `ready_to_collect`, plus elapsed time and accumulated points |
| `POST` | `/api/v1/earning/start` | Start a session (`409` if one is already active) |
| `POST` | `/api/v1/earning/collect` | Credit `floor(min(elapsed, max_hours) * hourly_rate)` and close the session |

Collect uses the idempotency key `earning_session:{session.id}`. If not enough time has elapsed to earn at least 1 point, the API returns `400`.

### Phase 7 — Daily check-in and tasks

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/v1/checkin/status` | `claimed_today`, current streak, daily reward (500), recent history |
| `POST` | `/api/v1/checkin` | Claim today's 500-point reward (`409` if already claimed). Streak continues from yesterday |
| `GET` | `/api/v1/tasks` | Active daily / mission / custom tasks with claimed status |
| `POST` | `/api/v1/tasks/{task_id}/claim` | Claim a task reward (`409` on duplicate). Play the Game requires at least one valid tap today |

### Phase 8 — Social media tasks

Official KRYVEX Bot account URLs (provided by the owner):

- YouTube: https://youtube.com/@kryvexbot (`manual_review`)
- X: https://x.com/KRYVEXBOTBOT (`manual_review`)
- TikTok: https://www.tiktok.com/@kryvexbot (`manual_review`)
- Telegram channel: https://t.me/KRYVEX147 (`backend_bot_check`)

The official Telegram **bot username** is still unset.

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/v1/social-tasks` | Enabled social cards, verification status, and claimed flag |
| `POST` | `/api/v1/social-tasks/{platform}/submit` | Submit a follow/subscribe for verification. Opening a link or submitting **never** awards points and never self-verifies YouTube, X, or TikTok |
| `POST` | `/api/v1/social-tasks/{platform}/claim` | Awards points only when status is `verified` and the reward has not already been claimed (`400` / `409` otherwise) |

Telegram verification (`backend/services/telegram_verify.py`) marks `verified` only when a recorded bot `/start` exists or, when `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHANNEL_ID` are configured, official `getChatMember` confirms membership. A failed or unconfigured check never marks `verified`.


## How to preview Phase 1

You only need a browser. No Termux, VPS, or paid hosting is required for this phase.

### On a computer

From the project root:

```bash
python3 -m http.server 8765 --directory frontend
```

Then open `http://127.0.0.1:8765/` in a mobile-sized browser window (around 390×844).

Alternatively, from `frontend/`:

```bash
python3 -m http.server 8765
```

### On an Android phone browser

After cloning or downloading the repository from GitHub, you can serve `frontend/` with any static server and open it in the phone browser. Until a public static host is set up in a later phase, you can also browse the source on GitHub:

https://github.com/ahmadrahmani147370-hype/kryvex-mini-app

The Mini App will be connected to a Telegram bot in Phase 12.

Database work in Phase 3 is done with a managed or local PostgreSQL URL. You can set `DATABASE_URL`, install Python packages, and run `alembic` / `pytest` from a cloud shell, GitHub Actions, or any environment that can reach the database. You do not need Termux or a VPS on your phone to keep the schema in GitHub.

## Project structure

```
kryvex-mini-app/
  frontend/
    index.html
    css/styles.css
    js/config.js
    js/telegram.js
    js/api.js
    js/state.js
    js/app.js
    assets/kryvex-mascot.jpg
  backend/
    main.py
    core/config.py
    core/telegram_auth.py
    core/security.py
    core/rate_limit.py
    api/deps.py
    api/schemas.py
    api/routes/health.py
    api/routes/auth.py
    api/routes/taps.py
    api/routes/transactions.py
    api/routes/earning.py
    api/routes/checkin.py
    api/routes/tasks.py
    api/routes/social.py
    services/game_settings.py
    services/fraud.py
    services/telegram_verify.py
    db/base.py
    db/session.py
    db/models.py
    db/ledger.py
    db/seed.py
  migrations/
    env.py
    script.py.mako
    versions/0001_initial_kryvex_schema.py
    versions/0002_telegram_bot_events.py
  tests/frontend/test_phase1_frontend.mjs
  tests/database/test_phase3_database.py
  tests/backend/test_phase4_auth.py
  tests/backend/test_phase5_taps.py
  tests/backend/test_phase6_earning.py
  tests/backend/test_phase7_checkin_tasks.py
  tests/backend/test_phase8_social.py
  .github/workflows/frontend-tests.yml
  .github/workflows/database-tests.yml
  .github/workflows/backend-tests.yml
  alembic.ini
  requirements.txt
  pytest.ini
  .env.example
  .gitignore
  README.md
```

Folders for the Telegram bot and admin dashboard will be added in later phases.

## Configuration

`frontend/js/config.js` holds Phase 1 constants:

- `API_BASE_URL: null` until the frontend is wired to the live API in a later phase
- Tap reward `1`. The preview UI still displays a local 1,000-tap counter; the backend rule is now unlimited slow taps
- Hourly earning `100` pts, max `8` hours
- Daily check-in `500` pts
- Qualified referral reward `2,000` pts
- Social accounts named **KRYVEX Bot**. The Phase 1 preview UI still leaves frontend `url` values unset until it is wired to the live API; the backend seed now stores the official account URLs

`.env.example` lists placeholder keys only, including `DATABASE_URL`, `TELEGRAM_BOT_TOKEN`, `JWT_SECRET_KEY`, and `CORS_ORIGINS`. Do not put real tokens in the repo.

## Testing Phase 1

Automated tests launch headless Chrome at a 390×844 mobile viewport, serve `frontend/`, and write screenshots to `preview-shots/` (gitignored).

```bash
cd tests/frontend
npm install
cd ../..
node tests/frontend/test_phase1_frontend.mjs
```

Chrome must be available on the machine (`google-chrome` or `chromium`), or set `CHROME_PATH`.

## Known limitations (honest)

- Local Preview Mode is used when the Mini App is opened without Telegram `initData`. Inside Telegram, the frontend authenticates with `POST /api/v1/auth/telegram` and talks to the live APIs.
- YouTube, X, and TikTok follows are not auto-verified. Submitting a social task only places it in manual review. Opening a link is not proof of completion and never awards points.
- Telegram channel verification needs a recorded bot `/start` or `TELEGRAM_BOT_TOKEN` plus `TELEGRAM_CHANNEL_ID` for official `getChatMember` checks. The official bot username is still unset.
- Referrals, the live leaderboard, the admin dashboard, Telegram bot runtime, and production hosting are not implemented yet (Phases 9–14).
- Free hosting in a later phase will not guarantee 24/7 uptime. That will be explained when we choose a host.

## Next step

Phase 9 (Referral system) is the next milestone after Phases 5–8.


## Phases 9–12 — Referrals, leaderboard, admin, and Telegram bot

### Phase 9 — Referral system

- New Mini App users can be attributed from a Telegram `start_param` such as `ref_<code>` or `<code>`.
- Self-referrals and unknown codes are ignored.
- Qualification requires 3 distinct UTC active days and either 100 valid taps or 1 verified mission, with no confirmed abuse (`users.status != active` or `fraud_scores.score >= 80` flags the referral instead of rewarding it).
- A qualifying referral credits the referrer **2,000 points once**, using the ledger idempotency key `referral_bonus:{referral.id}`.
- Suspicious bursts (more than 10 referrals in 1 hour) raise the referrer's fraud score but never auto-ban the account.
- `GET /api/v1/referrals` returns the player's code, invited/qualified counts, and an official `https://t.me/<bot>?start=ref_<code>` link only when `TELEGRAM_BOT_USERNAME` is configured. A bot username is never invented.

### Phase 10 — Leaderboard and profile

- `GET /api/v1/leaderboard?period=daily|weekly|all_time` ranks active users from PostgreSQL (all-time uses `balances.total_earned`; daily/weekly sum positive ledger amounts).
- `GET /api/v1/profile` returns points, taps, referral stats, and the last 30 check-in and task/social history items.

### Phase 11 — Admin dashboard

- Admin passwords are hashed with stdlib `hashlib.scrypt`. Create or rotate an admin with `python -m backend.db.create_admin`.
- Admin JWTs use `typ="admin"` and cannot be used as player tokens.
- The API covers analytics, user search/ban/suspend/unban, game settings, tasks, official social accounts, social verification review, transaction CSV export, fraud accounts, and an immutable audit log.
- A mobile-friendly dashboard lives at `/admin` (same purple-gold KRYVEX identity, official mascot emblem) and is designed for an Android phone browser.

### Phase 12 — Official Telegram bot

- `POST /api/v1/bot/webhook` is protected by `X-Telegram-Bot-Api-Secret-Token`.
- `/start` and `/start ref_<code>` register the Telegram user if needed, record referral attribution, store a `TelegramBotEvent(event_type="start")` for the Telegram social task, and send a welcome message with an **Open KRYVEX Game** WebApp button when `MINI_APP_URL` is configured.
- Notification helpers: `send_daily_checkin_reminder` and `send_earning_ready_notification`.
- Webhook mode is intended for free web hosting (no VPS or Termux). A long-polling runner is available for local testing: `python -m bot.bot`.

### Live frontend wiring

The Mini App auto-detects the live backend when it is served from the same origin or when `window.KRYVEX_API_BASE_URL` / `?api=` is set, and only enters live mode when Telegram `initData` is present. The Home screen shows **ENERGY X / 1,000** with a progress bar, a `+1 energy / 3s` regeneration countdown, and an Energy Depleted state; points and energy shown in live mode come only from backend responses. Official social buttons open:

- YouTube: https://youtube.com/@kryvexbot
- X: https://x.com/KRYVEXBOTBOT
- TikTok: https://www.tiktok.com/@kryvexbot
- Telegram: https://t.me/KRYVEX147

Opening a link still never self-verifies and never awards points.

### New tests

- `tests/backend/test_phase9_referrals.py`
- `tests/backend/test_phase10_leaderboard_profile.py`
- `tests/backend/test_phase11_admin.py`
- `tests/backend/test_phase12_bot.py`
- `tests/frontend/test_admin_ui.mjs`

Run locally:

```bash
pytest -v tests/database/ tests/backend/ tests/e2e/
node tests/frontend/test_phase1_frontend.mjs
node tests/frontend/test_admin_ui.mjs
```

## Phases 13–14 — Deployment readiness and final testing

Phase 13 packages KRYVEX so it can be deployed and managed from an Android phone browser (no Termux, no VPS, no PC).

- `Dockerfile` (Python 3.12-slim) and `docker-entrypoint.sh` apply migrations, seed defaults, optionally upsert the admin user from `ADMIN_USERNAME` / `ADMIN_PASSWORD`, and start uvicorn on `$PORT`.
- `render.yaml` describes a single **Render Free** Docker web service that auto-deploys from GitHub `main`, with health checks on `/api/v1/health`. Secrets use `sync: false` so they are entered in the Render dashboard, never committed to git.
- Use **Neon or Supabase free PostgreSQL**, not Render's free Postgres (Render's free database expires after 30 days).
- Step-by-step Android Chrome instructions: [`docs/ANDROID_DEPLOYMENT_GUIDE.md`](docs/ANDROID_DEPLOYMENT_GUIDE.md)

Phase 14 adds `tests/e2e/test_phase14_e2e.py`, which starts a real local uvicorn HTTP server against PostgreSQL and covers Mini App and admin static files, health, bot `/start`, Telegram HMAC login, unlimited slow taps (including `429` bursts), hourly earning, daily check-in, daily tasks, social verification (YouTube stays pending; Telegram verifies from the recorded `/start`), admin approval, CSV export, audit logs, referral qualification, and leaderboard/profile data.

### Honest free-hosting limitations

- Render Free web services spin down after about 15 minutes of inactivity. The next request usually takes 30–60 seconds to wake the service.
- Monthly free instance hours, bandwidth, and build minutes apply. The service can be suspended if those caps are reached.
- The container filesystem is ephemeral. All player data must (and does) live in PostgreSQL.
- **24/7 uptime is not guaranteed on free tiers.**
- Game points are off-chain and have no guaranteed monetary value. There is no TON integration and no airdrop.

### Still needed from the owner (one-time, in the Android browser)

- Official Telegram **bot** `@username` (the channel `https://t.me/KRYVEX147` is already configured; the bot username is separate and must not be invented)
- Create the Neon or Supabase database and the Render service using the Android guide
- After those steps, the live Mini App URL will be `https://<YOUR-RENDER-URL>` and the Admin Dashboard will be `https://<YOUR-RENDER-URL>/admin`

## Public advertisement page

A standalone, mobile-first promotional landing page is served at:

https://kryvex-mini-app.onrender.com/promo

It is static HTML/CSS under `frontend/promo/` and does not change the Mini App (`/`) or the Admin Dashboard (`/admin/`). The primary call to action opens the official Telegram channel `https://t.me/KRYVEX147` until the official bot username is provided. The page states clearly that KRYVEX points are in-app points, not cryptocurrency, and have no guaranteed cash value.

```bash
node tests/frontend/test_promo_page.mjs
pytest -q tests/backend/test_promo_page.py
```

## Global Multiplayer Boss Battle

Every KRYVEX player attacks **one shared Boss HP pool**. Only **one Boss can be active at a time**. PostgreSQL enforces this with the partial unique index `uq_bosses_single_active`. A Boss is in one of these states: `upcoming`, `active`, `defeated`, `expired` or `stopped`.

### Player experience

- A **Boss banner** on Home and at the top of Earn opens the Boss screen in one tap. The screen shows the Boss image, name, description, a live HP bar, a countdown, attack energy, the ATTACK BOSS button, your damage, your rank, the participant count, total damage, the Top 10 damage leaderboard and the reward rules.
- **The server calculates all damage.** The client sends only an `idempotency_key`. The server rolls damage between the Boss's `min_damage` and `max_damage`, then clamps it to the remaining HP.
- **Attack energy** is separate from tap energy. Defaults are 100 max, 1 energy per attack, +1 every 60 s and a 2 s cooldown. It regenerates from server timestamps; client timers are display-only.
- **Rewards are KRYVEX points, paid only if the Boss is defeated.** They are credited exactly once through the immutable ledger. Defaults are 500 for participation (minimum 1 damage) plus rank bonuses: #1 10,000, #2 5,000, #3 2,500, #4–#10 1,000. If the Boss expires or an admin stops it, nobody is paid. KRYVEX points are off-chain in-app points. They are not tokens, cash or a promise of any airdrop.
- Leaderboard names fall back in this order: `@username`, then first name, then `Player #ID`. Ties are broken by who reached that damage first, then by user id.

### Attack rules (server-side, `POST /api/v1/boss/attack`)

Each attack runs in one transaction. It locks the Boss row with `SELECT … FOR UPDATE`, then the participant row. In that transaction the server:

1. Replays a duplicate `idempotency_key` instead of attacking twice.
2. Rejects the attack if the Boss is not active (409 `boss_not_active`, `boss_defeated` or `boss_expired`). An overdue Boss is expired first.
3. Enforces the cooldown (429 `attack_cooldown` with `retry_after_ms`), the energy check (429 `attack_energy_depleted` with `seconds_to_next_energy`) and a burst cap of 120 attempts per minute (429 `attack_rate_limited`, also recorded as a fraud signal).
4. Writes an append-only `boss_attacks` row. Only one killing blow per Boss is possible (`uq_boss_attacks_single_killing_blow`).
5. On the killing blow, marks the Boss `defeated` and distributes rewards in the same transaction. Each reward uses its own savepoint and the ledger idempotency key `boss:{boss_id}:reward:{type}:{user_id}`.

If any reward row fails, it is marked `failed` and can be retried safely from the admin panel. A player can also call `POST /boss/{id}/rewards/claim`. A retry can never pay twice.

### Endpoints

| Method & path | Auth | Purpose |
| --- | --- | --- |
| `GET /api/v1/boss/current` | player JWT | Active / next / latest Boss, your energy, rank, damage, Top 10, rewards |
| `POST /api/v1/boss/attack` · `POST /api/v1/boss/{id}/attack` | player JWT | Server-side attack (`{"idempotency_key": "..."}`) |
| `GET /api/v1/boss/{id}/leaderboard` | player JWT | Top 10 + your rank |
| `GET /api/v1/boss/{id}/rewards` | player JWT | Reward rules + your rewards |
| `POST /api/v1/boss/{id}/rewards/claim` | player JWT | Idempotent retry of your own pending/failed rewards (defeated Bosses only) |
| `GET /api/v1/boss/history` | player JWT | Past Bosses and your results |
| `GET /api/v1/boss/images/{image_id}` | public | Uploaded Boss image (raster only, `nosniff`) |
| `GET/POST /api/v1/admin/bosses` | admin JWT | List / create (start now or schedule) |
| `GET/PATCH /api/v1/admin/bosses/{id}` | admin JWT | Detail + events / edit (audited diff) |
| `POST /api/v1/admin/bosses/{id}/start` · `/stop` | admin JWT | Start / stop (audited) |
| `POST /api/v1/admin/bosses/{id}/image` | admin JWT | Preset or upload (PNG/JPEG/WEBP/GIF ≤ 1 MB; SVG rejected) |
| `GET /api/v1/admin/bosses/{id}/participants` · `/attacks` · `/rewards` | admin JWT | Rankings, attack history, reward status |
| `POST /api/v1/admin/bosses/{id}/rewards/retry` | admin JWT | Retry pending/failed rewards (never double-pays) |

Every admin Boss action writes an `admin_audit_logs` row (`boss.create`, `boss.update`, `boss.start`, `boss.stop`, `boss.image`, `boss.rewards_retry`). It also writes a `boss_event_history` row.

### Database (migration `0005_boss_battle_system`)

The migration adds six tables: `bosses`, `boss_participants`, `boss_attacks`, `boss_reward_distributions`, `boss_event_history` and `boss_images`. Uploaded images live in Postgres because Render's filesystem is ephemeral. The migration is additive: it does not touch existing tables or data. `alembic downgrade 0004_energy_tap_system` drops only the Boss tables.

```bash
alembic upgrade head          # applies 0005 (docker-entrypoint.sh does this on deploy)
python -m backend.db.seed     # also creates the launch Boss once (see below)
```

**Launch Boss.** On the first deploy after this migration, the seed creates one real battle called "KRYVEX Warlord" (1,000,000 HP, 24 h, default rules). This only happens if the `bosses` table is empty. It never runs again once any Boss exists. Set `KRYVEX_SEED_FIRST_BOSS=false` to skip it. After it ends, create or schedule the next Boss from **/admin → Boss Battle**.

**Environment variables.** No new required variables. The only addition is the optional `KRYVEX_SEED_FIRST_BOSS` (default `true`).

### Admin: Boss Battle tab

Open `/admin` and go to **Boss Battle**. From there you can:

- Create a Boss: name, description, image preset, HP, duration, start now or schedule, and attack and reward rules.
- Manage a Boss: edit it (HP can only rise above damage already dealt; rules lock once it ends), switch the preset image or upload a new one, start, stop, and view rankings, attack history, reward status and events.
- Retry failed rewards.

### Tests

```bash
source .venv/bin/activate && alembic upgrade head
python -m pytest -q tests/backend/test_boss_battle.py   # 24 Boss tests (part of the full suite)
python -m pytest -q                                      # full backend suite
node tests/frontend/test_phase1_frontend.mjs             # Mini App UI incl. Boss screen at 390×844 and 360×740
node tests/frontend/test_admin_ui.mjs                    # admin UI incl. Boss Battle tab (needs DATABASE_URL)
```

The Boss tests cover:

- Concurrent attackers (real threads)
- Simultaneous final blows (exactly one killing blow)
- HP reaching exactly 0
- Attacks after defeat or expiry
- Cooldown
- Energy depletion and regeneration
- Duplicate requests
- Concurrent reward retries
- A crash during reward distribution
- Missing usernames
- Leaderboard ties
- Admin edits during a battle
- Rapid clicks
- Expiry and the start of a new Boss
- Auth and admin permissions
- Image upload validation
- A migration up → down → up round trip

## Tap processing (one tap = one request = one point)

How a tap works in the live Mini App (`frontend/js/tapEngine.js` + `POST /api/v1/taps`):

1. Every tap gets its own idempotency id (`client_batch_id`) and is sent **immediately** as
   its own request (`tap_count: 1`). Up to 4 tap requests run in parallel; nothing waits for
   "more taps" and the button is never disabled because a request is pending.
2. The server locks the user row, validates `tapping_enabled`, the cooldown, the per-minute
   rate limit and energy (server UTC timestamps only), credits exactly `points_per_tap`
   through the immutable ledger, and **commits before the response is sent** (all routes use
   `Depends(get_db, scope="function")`).
3. The balance shown is `last server balance + taps still in flight`. Server snapshots are
   ordered by `total_taps`, so stale / out-of-order responses never move the balance back.
   Rejected taps are rolled back with a clear message; network failures are retried with the
   **same** id (never double-credited) and then rolled back + resynced if still unknown.

Rules (admin-configurable in **Admin → Settings**): 1 point per tap, max energy 1,000,
1 energy per tap, +1 energy every 3 seconds (also while the app is closed), no daily limit,
`tap_cooldown_ms = 0` by default (the 0.2 s cooldown was removed on request; set it back to
`200` at any time — the client then paces taps to the server cooldown automatically).

Tests:

```bash
pytest -q tests/backend/test_tap_reliability.py      # 13 tap scenarios, real Postgres + real concurrency
node tests/frontend/test_tap_engine.mjs              # tap engine (out-of-order, retries, rollback)
node tests/frontend/test_tap_live_e2e.mjs            # headless Chrome against the real backend + Postgres
```

Migration `0006_taps_user_created_index` only adds an index on `taps (user_id, created_at)`
for the per-minute rate check (no data is changed).

## TON in-app purchases (Boost Shop)

Players connect a TON wallet with [TON Connect](https://docs.ton.org/ecosystem/ton-connect/overview)
(`@tonconnect/ui` loaded lazily from a pinned, SRI-protected CDN URL; the app serves
`/tonconnect-manifest.json` itself) and pay for optional boosts in TON. The server only
*receives* TON: no private key or paid service is involved.

| Product | Code | Price | Effect |
| --- | --- | --- | --- |
| Instant Energy Refill | `energy_refill` | 0.1 TON | Energy to maximum immediately |
| 2x Auto-Earn Boost | `double_earn` | 0.3 TON | Doubles auto-earn for one 8-hour session (applied to the running session, otherwise the next one) |
| Streak Shield | `streak_shield` | 0.2 TON | Keeps the daily check-in streak if up to 3 days were missed; used automatically, once |
| KRYVEX Pro (30 days) | `pro_monthly` | 1 TON | PRO badge (profile + leaderboard), 2x auto-earn, energy refills 2x faster; buying again extends the expiry; no auto-charge |

Prices are constants in `backend/services/ton_shop.py` (`PRODUCTS`). 2x boosts never stack
(Pro and the paid boost both double the rate once per session; a queued boost waits).

Flow: `POST /api/v1/ton/orders` creates an order with a unique comment (`kvx-...`) ->
the wallet sends the amount to `TON_RECEIVER_ADDRESS` with that comment ->
`POST /api/v1/ton/orders/{id}/verify` reads the receiver's recent incoming transfers from the free
public toncenter API and matches receiver + amount (>= price) + comment on a successful,
non-bounced transfer. The first match marks the order paid (unique `tx_hash`) and grants it
exactly once. Other endpoints: `GET /api/v1/ton/config` (public), `GET /api/v1/ton/orders`.

Environment variables (all optional): `TON_RECEIVER_ADDRESS` (public address, user-friendly or raw;
unset = shop shows "coming soon"), `TON_NETWORK` (`mainnet` default, or `testnet`),
`TONCENTER_API_KEY` (optional, only raises the rate limit), `TONCENTER_BASE_URL`.
Tests: `tests/backend/test_ton_shop.py` and `tests/frontend/test_ton_shop_e2e.mjs`.
