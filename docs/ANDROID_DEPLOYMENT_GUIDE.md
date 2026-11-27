# KRYVEX Android Browser Deployment Guide

This guide walks you through deploying and managing KRYVEX entirely from an **Android phone browser** (Chrome is recommended).

You do **not** need:

- Termux
- A VPS
- A computer
- Your phone to stay switched on after deployment (the app runs on the host, not on your phone)

You **do** need:

- A GitHub account with access to [kryvex-mini-app](https://github.com/ahmadrahmani147370-hype/kryvex-mini-app)
- Your official Telegram bot token from [@BotFather](https://t.me/BotFather)
- About 20–30 minutes for the first setup

After this setup, players can open the Mini App even when your phone is off. Free hosting still has limits — read section 7 carefully. **24/7 uptime is not guaranteed on free tiers.**

---

## 1. Create a free managed PostgreSQL database

Do **not** use Render's free Postgres for KRYVEX. It expires and is deleted **30 days after you create it**, which would wipe player balances and the points ledger.

Use **Neon** or **Supabase** instead. Both have a lasting free tier (with their own storage, compute, and pause limits). Either one is fine.

### Option A — Neon (recommended starting point)

1. Open [https://neon.tech](https://neon.tech) in Chrome and sign up (GitHub login is easiest).
2. Create a new project. A suggested name is `kryvex`.
3. When the project is ready, open **Dashboard → Connection details**.
4. Choose the **URI** connection string. It looks like:

   ```
   postgresql://USER:PASSWORD@HOST/DATABASE?sslmode=require
   ```

5. Copy the full URI. If it does not already end with `?sslmode=require`, add that query string.
6. Paste it somewhere private (a notes app you do not share). Never put it in GitHub, chat, or a screenshot you post.

KRYVEX accepts `postgresql://`, `postgres://`, and `postgresql+psycopg://` URLs. You can paste the Neon URI as-is.

Neon free compute may sleep when idle. The first request after a sleep can take a few extra seconds. This is normal on the free tier.

### Option B — Supabase

1. Open [https://supabase.com](https://supabase.com) in Chrome and sign up.
2. Create a new project named `kryvex`. Choose a strong database password and save it privately.
3. Wait for the project to finish provisioning.
4. Open **Project Settings → Database**.
5. Copy the **URI** connection string under Connection string. Use the mode that includes SSL (`?sslmode=require`).
6. If the URI shows a password placeholder such as `[YOUR-PASSWORD]`, replace it with the real database password.

Supabase free projects can be paused after a long period of inactivity. You can unpause them from the Supabase dashboard.

### After you have `DATABASE_URL`

Keep this value private. You will paste it into Render in the next step. The first deploy runs `alembic upgrade head` and `python -m backend.db.seed` automatically, so you do not create tables by hand.

---

## 2. Deploy on Render Free from Android Chrome

1. Open [https://render.com](https://render.com) in Chrome and sign up (GitHub login is easiest).
2. Connect the GitHub account that owns `kryvex-mini-app` when Render asks for repository access.
3. In the Render Dashboard, tap **New → Blueprint**.
4. Select the `kryvex-mini-app` repository. Render will read `render.yaml` from the `main` branch.
5. Confirm the service name (`kryvex-mini-app`), the **Free** plan, and that it will auto-deploy from `main`.
6. Fill in every environment variable Render shows (see section 3). Leave `JWT_SECRET_KEY` alone if Render offers to generate it.
7. Tap **Apply** / **Deploy**. The first build usually takes several minutes.
8. When the deploy succeeds, open the service page and copy the public URL. It looks like:

   ```
   https://kryvex-mini-app.onrender.com
   ```

   Your exact subdomain may differ. This URL is your **Mini App URL** and the base of the Admin Dashboard (`https://<YOUR-RENDER-URL>/admin`).

The health check path is `/api/v1/health`. After a successful start you should see `{"status":"ok","database":"connected",...}` (the first load after a sleep can take 30–60 seconds).

---

## 3. Configure environment variables

Render will prompt you for values that are marked `sync: false` in `render.yaml`. Paste them in the dashboard. **Never commit these values to GitHub.**

| Variable | What to enter |
| --- | --- |
| `DATABASE_URL` | The Neon or Supabase URI from section 1, including `?sslmode=require` |
| `TELEGRAM_BOT_TOKEN` | The token from [@BotFather](https://t.me/BotFather) (see below) |
| `TELEGRAM_BOT_USERNAME` | The official bot username **without** the `@`, once you have it (do not invent one) |
| `TELEGRAM_CHANNEL_ID` | `@KRYVEX147` (the official KRYVEX Telegram channel) |
| `TELEGRAM_WEBHOOK_SECRET` | A long random string you create (letters and numbers, at least 32 characters). Save it privately. You will reuse it when setting the webhook. |
| `JWT_SECRET_KEY` | Let Render generate this (`generateValue: true`) |
| `MINI_APP_URL` | Your public Render URL, for example `https://<YOUR-RENDER-URL>` |
| `CORS_ORIGINS` | The same public Render URL (no trailing slash). If you later add another frontend origin, separate them with commas. |
| `ADMIN_USERNAME` | The username you want for the mobile Admin Dashboard |
| `ADMIN_PASSWORD` | A strong password, at least 8 characters. Save it privately. |

If you later change `ADMIN_USERNAME` or `ADMIN_PASSWORD` and redeploy, the container entrypoint updates that admin user (or creates it) without failing if it already exists.

### How to get `TELEGRAM_BOT_TOKEN` from BotFather

1. Open Telegram and start a chat with [@BotFather](https://t.me/BotFather).
2. Send `/mybots` and select your existing KRYVEX bot. (If you have not created it yet, use `/newbot` and follow the prompts.)
3. Open **API Token** and copy the token.
4. Paste it only into Render's environment variable field.

Do **not** paste the token into GitHub, this repository, email, or a group chat. If a token is ever exposed, revoke it in BotFather and create a new one, then update Render and the webhook.

`TELEGRAM_BOT_USERNAME` is the bot's `@username` without the `@`. The official KRYVEX Telegram **channel** is already known (`https://t.me/KRYVEX147`). The bot username is separate — use the real one from BotFather and do not invent it.

---

## 4. Connect the existing Telegram bot and Mini App

Do this after the Render URL is live.

### 4.1 Set the Mini App menu button

1. Open [@BotFather](https://t.me/BotFather) in Telegram.
2. Send `/mybots`, select your KRYVEX bot, then **Bot Settings → Menu Button** (or send `/setmenubutton`).
3. Set the button title to something like `Open KRYVEX`.
4. Set the URL to your Mini App URL:

   ```
   https://<YOUR-RENDER-URL>
   ```

Players can now open the game from the bot's menu button.

### 4.2 Set the webhook from the Android Chrome address bar

The bot uses a webhook, so Telegram delivers `/start` messages to KRYVEX even when no phone is online.

1. In Chrome, type the following URL in the address bar. Replace the two placeholders with your real values. There should be **no spaces**.

   ```
   https://api.telegram.org/bot<TOKEN>/setWebhook?url=https://<YOUR-RENDER-URL>/api/v1/bot/webhook&secret_token=<YOUR-SECRET>
   ```

   - `<TOKEN>` is `TELEGRAM_BOT_TOKEN`
   - `<YOUR-RENDER-URL>` is the Render hostname, without a trailing slash
   - `<YOUR-SECRET>` is the same value as `TELEGRAM_WEBHOOK_SECRET`

2. Chrome should show a JSON response such as `{"ok":true,"result":true,"description":"Webhook was set"}`.
3. Optional check (also in the address bar):

   ```
   https://api.telegram.org/bot<TOKEN>/getWebhookInfo
   ```

   Confirm that `url` points at `/api/v1/bot/webhook` and that there is no last error.

4. In Telegram, send `/start` to your bot. You should get a KRYVEX welcome message. Once `MINI_APP_URL` is set, the message includes an **Open KRYVEX Game** button.

If the webhook URL is wrong or the secret does not match, Telegram updates are rejected with `403`. Fix the values in Render, redeploy if needed, and run `setWebhook` again.

---

## 5. Manage KRYVEX from `/admin` on your Android phone

1. In Chrome, open:

   ```
   https://<YOUR-RENDER-URL>/admin
   ```

2. Sign in with `ADMIN_USERNAME` and `ADMIN_PASSWORD`.
3. Use the dashboard in portrait mode. It is built for a phone-sized screen.

What you can do there:

- **Analytics** — total users, points distributed, daily/weekly active users, referral counts, and social task completions.
- **Users** — search players, open a profile, and **ban** or **suspend** an account (or restore it to active). Every change is written to the immutable audit log.
- **Game settings** — adjust energy tapping (points per tap, max energy, energy per tap, regen interval, `tap_cooldown_ms` with 0 = no cooldown, tapping on/off, `max_taps_per_minute`), hourly earning rate, daily check-in reward, and referral rules. Changes apply on the server immediately.
- **Social verifications** — review YouTube, X, and TikTok submissions. Approve or reject them. Players cannot self-verify those platforms, and they cannot claim points until you approve. The Telegram task can auto-verify from a recorded `/start` or official `getChatMember` check when configured.
- **Transactions** — browse the ledger and **export a CSV** report.
- **Audit logs** — read the immutable record of admin actions. Those rows cannot be edited or deleted.
- **Boss Battle** — run the global multiplayer Boss:
  - **Create** a Boss: name, description, preset image, total HP, duration in hours, start now or schedule a start time, attack rules (min/max damage, max energy, energy per attack, regen seconds, cooldown) and reward rules (participation, minimum damage, rank #1/#2/#3/#4–10).
  - Tap **Manage** to edit a Boss, switch its preset image, or upload a PNG/JPEG/WEBP/GIF up to 1 MB. SVG is rejected for safety.
  - Use **Start** and **Stop**.
  - Read **Rankings**, **Attacks**, **Rewards** and **Events**.
  - Tap **Retry rewards** if any reward shows `failed`.
  - Only one Boss can be active. Rewards are paid automatically, once, when a Boss is defeated. Expired or stopped Bosses pay nothing. Every action is in the audit log.

Official social links already seeded in the database:

- YouTube: https://youtube.com/@kryvexbot
- X: https://x.com/KRYVEXBOTBOT
- TikTok: https://www.tiktok.com/@kryvexbot
- Telegram channel: https://t.me/KRYVEX147

---

### Boss Battle deployment notes

- Nothing to configure. On deploy, `docker-entrypoint.sh` runs `alembic upgrade head`, which applies migration `0005_boss_battle_system`. The migration is additive and does not change existing data.
- Next, `python -m backend.db.seed` creates the launch Boss "KRYVEX Warlord" (1,000,000 HP, 24 hours). This happens only if no Boss has ever existed. To skip it, add the environment variable `KRYVEX_SEED_FIRST_BOSS=false` in Render before deploying.
- To check that it is live, open `https://<YOUR-RENDER-URL>/api/v1/boss/current` in Chrome. A `401` response is expected because it needs a Telegram login, and it shows the route exists. Then open the Mini App in Telegram and tap the Boss banner.
- If the old screen still shows in Telegram, close the Mini App fully and reopen it. Telegram's WebView can cache the previous version briefly.
- Rollback, only if needed, from a shell with `DATABASE_URL`: `alembic downgrade 0004_energy_tap_system`. This drops only the Boss tables.

---

## 6. View logs and troubleshoot common issues

### Live logs on Render

1. Open the `kryvex-mini-app` service in the Render Dashboard.
2. Tap **Logs**.
3. Watch the latest deploy and runtime output. The entrypoint prints migration, seed, and admin-bootstrap messages before uvicorn starts.

After you push to `main`, Render auto-deploys. If a build fails, the Logs and Events tabs show the reason.

### Common issues

**The first tap or page load is slow (30–60 seconds)**  
Render Free spins the web service down after about 15 minutes with no traffic. The next request wakes it. This is expected on the free plan. Neon compute may also take a moment to wake.

**`401` invalid `initData`**  
The Mini App must send the official Telegram-signed `initData` string. Causes include:

- `TELEGRAM_BOT_TOKEN` in Render does not match the bot that hosts the Mini App
- The `initData` is older than the allowed window (default 5 minutes)
- Opening the frontend outside Telegram (there is no valid `initData` in a normal browser tab)

Fix the token, reopen the Mini App from the Telegram bot button, and try again.

**`403` webhook secret mismatch**  
`TELEGRAM_WEBHOOK_SECRET` in Render must be exactly the `secret_token` used in `setWebhook`. Reset the webhook with the same secret after any change.

**Postgres SSL / connection errors**  
Use a URI that includes `?sslmode=require`. Confirm the Neon or Supabase project is not paused. Check that the password in `DATABASE_URL` has no missing characters (special characters should stay URL-encoded if the host provided them that way).

**Health check fails / deploy keeps restarting**  
Open `https://<YOUR-RENDER-URL>/api/v1/health`. If the database cannot be reached, the API returns `503`. Re-check `DATABASE_URL`, then redeploy.

**Forgot the admin password**  
Set `ADMIN_USERNAME` and `ADMIN_PASSWORD` in Render and redeploy. The entrypoint updates the existing admin (or creates it) without failing.

**Need to rotate the Telegram bot token**  
Revoke and reissue it in BotFather, update `TELEGRAM_BOT_TOKEN` in Render, redeploy, and run `setWebhook` again with the new token.

---

## 7. Honest free-hosting limitations

Please read this before promising players a always-on game:

- **Render Free web services spin down after about 15 minutes of inactivity.** The next request (the first tap or page open) usually takes **30–60 seconds** (Render documents about a minute) to wake the service. A loading page may appear during that time.
- **Monthly caps apply.** Render grants a limited number of free instance hours (currently 750 per workspace per month), plus outbound bandwidth and build pipeline minutes. If hours or bandwidth run out, the service can be suspended until the next month or until you upgrade.
- **The container filesystem is ephemeral.** Uploaded files inside the container are lost on restart, redeploy, or spin-down. Player data must live in PostgreSQL (Neon or Supabase), which this project already does.
- **Render's own free Postgres expires after 30 days.** That is why this project uses Neon or Supabase instead.
- **Neon and Supabase free tiers also have limits** (storage, compute hours, and possible auto-pause). They are still the better free choice because they do not wipe the database after 30 days.
- **Free services may be restarted by the host at any time.**
- **24/7 uptime is NOT guaranteed on free tiers.** Do not promise guaranteed uptime, token value, an airdrop, or an exchange listing. Game points are off-chain and have no guaranteed monetary value.

When you outgrow the free tier, you can upgrade the Render service to a paid always-on plan and/or raise the database plan on Neon or Supabase. That is optional and is not required to finish this setup.

---

## Quick checklist

- [ ] Neon or Supabase project created, `DATABASE_URL` copied with `?sslmode=require`
- [ ] Render Blueprint deployed from `kryvex-mini-app` / `main` on the Free plan
- [ ] All environment variables set (token, webhook secret, Mini App URL, admin login)
- [ ] `https://<YOUR-RENDER-URL>/api/v1/health` returns `database: "connected"`
- [ ] BotFather menu button points at `https://<YOUR-RENDER-URL>`
- [ ] Webhook set with `secret_token` matching `TELEGRAM_WEBHOOK_SECRET`
- [ ] `/start` in Telegram returns the KRYVEX welcome message
- [ ] `https://<YOUR-RENDER-URL>/admin` opens on your phone and you can sign in
- [ ] **Boss Battle** tab in `/admin` shows the launch Boss (or create one), and the Boss banner appears on Home in Telegram
