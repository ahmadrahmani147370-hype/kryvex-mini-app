# KRYVEX Mini App

KRYVEX is a Telegram Mini App tap-to-earn game. This repository is being built in phases.

**GitHub repository:** https://github.com/ahmadrahmani147370-hype/kryvex-mini-app

**Current status:**

- Phase 1 — Branding and Frontend: **complete**
- Phase 2 — GitHub repository and initial push: **complete**
- Phase 3 — PostgreSQL database schema, Alembic migrations, and real database tests: **complete**
- Phase 4 — FastAPI backend and Telegram Mini App authentication: **complete**

Later phases (not built yet): server-validated taps, hourly earning, tasks, social verification, referrals, leaderboard, admin dashboard, Telegram bot wiring, and deployment.

## Branding

The official KRYVEX mascot is used everywhere as the game character:

- `assets/kryvex-mascot.jpg`
- `frontend/assets/kryvex-mascot.jpg`

Palette: dark purple (`#140A24`, `#1B0F33`), royal purple (`#5B21B6`, `#7C3AED`), gold (`#F5B800`, `#FFD84D`), white, and black/navy (`#090714`, `#0F1226`).

## Phase 1 — what you can preview

A complete mobile-first frontend with all main game screens:

- **Home** — mascot tap-to-earn, balance, earning status, daily check-in (500 pts), task shortcuts. The Phase 1 preview still shows a local daily tap counter; Phase 4 public config now uses **unlimited taps at a slow pace** (2-second cooldown, max 30 taps/minute).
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
- Phase 3+4 database and API tests against `postgres:16` (`.github/workflows/backend-tests.yml`)

GitHub Pages alone is **not** enough for the backend and database. Hosting choices will be decided in the deployment phase.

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

Official social `account_url` and `bot_username` values are stored as `NULL` until the owner provides the real URLs and bot username. Seed data does not invent them.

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

This is idempotent. It inserts default `system_settings`, default daily/mission `tasks` (500–2,000 points), and the four official `social_accounts` named **KRYVEX Bot** with `account_url = NULL` and `bot_username = NULL`. Existing rows are left unchanged.

### Database tests

The suite talks to a real PostgreSQL database (not SQLite):

```bash
pytest -v tests/database/
```

It covers all 15 tables, seed idempotency (and zero invented social URLs), atomic ledger credits, duplicate idempotency keys, immutable ledger/audit triggers, duplicate check-in and task-claim rejection, the one-active-session index, social verification statuses, referral rules, fraud-score bounds, and admin/settings rows.

GitHub Actions starts `postgres:16`, runs the Alembic upgrade/downgrade/upgrade round-trip, seeds defaults, and then runs `pytest -v tests/database/`.

A managed production database will be provisioned in the deployment phase. This repository does not silently use a paid host.


## Phase 4 — FastAPI backend and Telegram authentication

Phase 4 adds a real FastAPI backend. The server verifies Telegram Mini App `initData` with HMAC-SHA256, issues JWT session tokens, and exposes public game settings from PostgreSQL. It does **not** yet accept taps, start earning sessions, claim tasks, or run the Telegram bot.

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

### Unlimited slow-tap rule

The published gameplay rule is now **unlimited daily taps at a slow pace**, stored in `system_settings`:

- `daily_tap_limit`: `null` (unlimited)
- `tap_cooldown_ms`: `2000`
- `max_taps_per_minute`: `30`
- `tap_reward_points`: `1`

These values are exposed by `GET /api/v1/config/public`. Server-side enforcement of the cooldown happens in Phase 5, when tap endpoints are added.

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
pytest -v tests/database/ tests/backend/
```

The Phase 4 suite talks to a real PostgreSQL database and verifies valid HMAC login, profile updates, tampered and expired `initData`, JWT handling, banned/suspended accounts, public config, and the auth rate limiter.

GitHub Actions starts `postgres:16`, applies Alembic migrations, seeds defaults, and runs `pytest -v tests/database/ tests/backend/`.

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
  assets/kryvex-mascot.jpg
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
    db/base.py
    db/session.py
    db/models.py
    db/ledger.py
    db/seed.py
  migrations/
    env.py
    script.py.mako
    versions/0001_initial_kryvex_schema.py
  tests/frontend/test_phase1_frontend.mjs
  tests/database/test_phase3_database.py
  tests/backend/test_phase4_auth.py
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
- Social accounts named **KRYVEX Bot** with `url: null` (URLs will be added when you provide them)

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

- The frontend preview still uses a local, clearly labeled ledger. It is not yet wired to the Phase 4 API, so preview taps, check-ins, and earning are still local.
- Server-validated taps, hourly earning, tasks, social verification, referrals, and the leaderboard are not implemented yet (Phases 5–10).
- Automatic earning in the frontend preview uses the device clock. Server timestamps will govern rewards in Phase 6.
- Social follow/subscribe cannot be verified yet. Link clicks are not proof of completion. Official account URLs will be stored in Phase 8.
- There is no admin dashboard or Telegram bot runner yet (Phases 11 and 12).
- Free hosting in a later phase will not guarantee 24/7 uptime. That will be explained when we choose a host.

## Next step

Phase 5 (Tap-to-Earn endpoints, including the unlimited slow-tap rule) starts only after Phase 4 is approved.
