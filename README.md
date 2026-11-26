# KRYVEX Mini App

KRYVEX is a Telegram Mini App tap-to-earn game. This repository is being built in phases.

**GitHub repository:** https://github.com/ahmadrahmani147370-hype/kryvex-mini-app

**Current status:**

- Phase 1 — Branding and Frontend: **complete**
- Phase 2 — GitHub repository and initial push: **complete**

Later phases (not built yet): database, FastAPI backend, server-validated taps, hourly earning, tasks, social verification, referrals, leaderboard, admin dashboard, Telegram bot wiring, and deployment.

## Branding

The official KRYVEX mascot is used everywhere as the game character:

- `assets/kryvex-mascot.jpg`
- `frontend/assets/kryvex-mascot.jpg`

Palette: dark purple (`#140A24`, `#1B0F33`), royal purple (`#5B21B6`, `#7C3AED`), gold (`#F5B800`, `#FFD84D`), white, and black/navy (`#090714`, `#0F1226`).

## Phase 1 — what you can preview

A complete mobile-first frontend with all main game screens:

- **Home** — mascot tap-to-earn, balance, remaining daily taps (1,000), earning status, daily check-in (500 pts), task shortcuts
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

GitHub Actions runs the Phase 1 frontend tests on every push and pull request to `main` (`.github/workflows/frontend-tests.yml`). The workflow installs Node.js 20, the `tests/frontend` dependencies, and Chrome, then runs `node tests/frontend/test_phase1_frontend.mjs`.

GitHub Pages alone is **not** enough for the future backend and database. Hosting choices will be decided in the deployment phase.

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
  tests/frontend/
    package.json
    package-lock.json
    test_phase1_frontend.mjs
  .github/workflows/frontend-tests.yml
  .env.example
  .gitignore
  README.md
```

Folders for backend, bot, migrations, and admin will be added in later phases.

## Configuration

`frontend/js/config.js` holds Phase 1 constants:

- `API_BASE_URL: null` until Phase 4
- Tap reward `1`, daily limit `1,000`
- Hourly earning `100` pts, max `8` hours
- Daily check-in `500` pts
- Qualified referral reward `2,000` pts
- Social accounts named **KRYVEX Bot** with `url: null` (URLs will be added when you provide them)

`.env.example` lists placeholder keys only. Do not put real tokens in the repo.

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

- There is no backend, database, or Telegram bot connection yet.
- Preview taps, check-ins, daily tasks, and earning use a local, clearly labeled preview ledger. This is not server verification.
- Automatic earning in this preview uses the device clock. Server timestamps will govern rewards in Phase 6.
- Social follow/subscribe cannot be verified yet. Link clicks are not proof of completion.
- Referral links, live leaderboards, and official user accounts depend on later phases.
- Free hosting in a later phase will not guarantee 24/7 uptime. That will be explained when we choose a host.

## Next step

Phase 3 (managed PostgreSQL and database models) starts only after Phase 2 is approved.
