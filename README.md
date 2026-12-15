# Muse Tap ✨ — Telegram Mini App tap-to-earn game

A Boinkers-style idle tap game, Muse-themed. Players tap the glowing Muse
orb to earn **Sparks** ✨, buy upgrades that earn Sparks per hour (even
offline, capped at 3 hours), claim a daily bonus, spin a fortune wheel,
invite friends for referral bonuses, and climb the leaderboard.

Sparks are in-game points only — they have no cash value.

The production bot is **@coinrushes_bot**. Everything runs as **one web
service**: `server.py` serves the game, the game API, and the Telegram bot
(via webhook). No separate worker process is needed, which is what makes
free hosting tiers workable. `bot.py` (long polling) is kept only as a
local fallback — do not run it at the same time as the webhook, Telegram
allows only one of the two.

## Files

| File | What it is |
|---|---|
| `index.html` | The Mini App frontend (single file, Telegram WebApp SDK). |
| `server.py` | Game backend + bot webhook + serves `index.html`. Python stdlib only, SQLite storage. |
| `setup_webhook.py` | One-time script: registers the webhook and the chat menu button with Telegram. |
| `bot.py` | Long-polling bot fallback for local testing only. |
| `Procfile` | Single `web` process for Procfile-style hosts. |

No pip installs needed — Python 3.10+ standard library only.
**No secrets in code.** The bot token is read from the environment.

## Run locally (preview in a browser)

```bash
cd telegram_game
python3 server.py            # http://localhost:8000
```

Open http://localhost:8000 — without a `BOT_TOKEN` the server runs in
**dev mode**: it accepts a test user (stored in your browser), so the full
game works for previewing. Add `?dev_user=alice` to play as a different
test user, and `?ref=<code>` to test referrals.

## Environment variables

| Variable | Meaning |
|---|---|
| `BOT_TOKEN` | Token from @BotFather for @coinrushes_bot. When set, Telegram `initData` is HMAC-validated on every game API call (real players only) and the webhook can reply to bot commands. Put it only in the host's env settings — never in code or chat. |
| `WEBAPP_URL` | Public HTTPS URL of this service, e.g. `https://muse-tap.onrender.com`. Used for the Play button in bot replies. (If unset, the server guesses it from the request Host header, but set it properly.) |
| `BOT_USERNAME` | Bot username without `@`, used to build referral links. Set to `coinrushes_bot` (this is also the built-in default). |
| `WEBHOOK_SECRET` | Long random secret (letters, digits, `_`, `-` only; 32+ characters). It becomes the webhook path `POST /webhook/<secret>` and the `secret_token` Telegram sends back in the `X-Telegram-Bot-Api-Secret-Token` header, which the server verifies. Invent your own — do not reuse the token. |
| `PORT` | Port to listen on. Render sets this automatically; leave it alone there. Default 8000 locally. |
| `DB_PATH` | SQLite file path. Default `game.db` beside `server.py`. Point it at a persistent disk if the host offers one. |
| `TELEGRAM_API_BASE` | Testing only. Overrides `https://api.telegram.org` so outbound Bot API calls can go to a local stub. Never set in production. |

## Deploy — one free web service (Render)

1. Push this folder to a GitHub repo (the `.gitignore` keeps the database
   and caches out).
2. On [render.com](https://render.com): **New → Web Service** → connect the
   repo. Settings:
   - Runtime: **Python 3**
   - Build command: leave empty (nothing to install — stdlib only). If
     Render insists on one, use `echo no build`.
   - Start command: `python3 server.py`
   - Instance type: **Free**
3. In the service's **Environment** tab, add:
   - `BOT_TOKEN` = the @coinrushes_bot token from @BotFather
   - `BOT_USERNAME` = `coinrushes_bot`
   - `WEBHOOK_SECRET` = a long random string you invent
   - `WEBAPP_URL` = leave for step 5 (you don't know the URL yet)
   - Do **not** set `PORT` — Render provides it.
4. Deploy. Render gives the service a public HTTPS URL like
   `https://muse-tap.onrender.com`. Open it — the game should load.
5. Set `WEBAPP_URL` to that exact URL (no trailing slash) in the
   Environment tab and let the service redeploy/restart.
6. Register the webhook + menu button with Telegram (run once, from your
   own computer or any shell — it only needs the env vars):

   ```bash
   BOT_TOKEN=<token> \
   WEBAPP_URL=https://muse-tap.onrender.com \
   WEBHOOK_SECRET=<same secret as on Render> \
   python3 setup_webhook.py
   ```

   Add `--dry-run` first if you want to see what it will send. The script
   calls `setWebhook` (with `secret_token`) and `setChatMenuButton`, then
   prints `getWebhookInfo` so you can confirm the webhook URL is set with
   no recent errors. Re-run it whenever `WEBAPP_URL` or `WEBHOOK_SECRET`
   changes.

   Equivalent curl commands, if you prefer:

   ```bash
   curl -X POST "https://api.telegram.org/bot<TOKEN>/setWebhook" \
     -H "Content-Type: application/json" \
     -d '{"url":"https://muse-tap.onrender.com/webhook/<WEBHOOK_SECRET>",
          "secret_token":"<WEBHOOK_SECRET>",
          "allowed_updates":["message"],"drop_pending_updates":true}'

   curl -X POST "https://api.telegram.org/bot<TOKEN>/setChatMenuButton" \
     -H "Content-Type: application/json" \
     -d '{"menu_button":{"type":"web_app","text":"Play ✨",
          "web_app":{"url":"https://muse-tap.onrender.com"}}}'
   ```

7. Open **@coinrushes_bot** in Telegram, send `/start`, tap
   **✨ Play Muse Tap** — the game opens inside Telegram. `/play` and
   `/help` work too, and referral links look like
   `https://t.me/coinrushes_bot?start=ref_<code>` (the game shows each
   player their own).

### Free-tier caveats (Render)

- **Sleep:** a free web service spins down after ~15 minutes without
  traffic. The next visit (or the next `/start`) wakes it, which takes
  roughly 30–60 seconds. Telegram retries webhook deliveries, so a
  `/start` sent while asleep is delayed, not lost — but the first reply
  and first game load will feel slow. This is the main free-tier trade-off.
- **Ephemeral disk:** the filesystem is wiped on every deploy and restart,
  so `game.db` (balances, upgrades, referrals) **resets** whenever the
  service redeploys or restarts. Fine for testing and a soft launch; for
  real players, attach a persistent disk (paid on Render) and set
  `DB_PATH` to a file on it, or move to a host/database with durable
  storage.
- One free service is enough — the bot rides along via webhook, so there
  is no worker to pay for or keep awake.

## BotFather finishing touches

The bot already exists (@coinrushes_bot); these are optional polish steps
in **@BotFather**:

1. **Rename the display name** so it matches the game (it currently shows
   as "COINRUSH"): `/mybots` → @coinrushes_bot → **Edit Bot** → **Edit
   Name** → `Muse Tap ✨`. (The username `@coinrushes_bot` cannot be
   changed; only the display name can.)
2. **Menu button:** `setup_webhook.py` already sets it via the API. To do
   it by hand instead: `/mybots` → @coinrushes_bot → **Bot Settings** →
   **Menu Button** → **Configure menu button** → paste your `WEBAPP_URL`
   → button text `Play ✨`.
3. Optional: `/setdescription` and `/setabouttext` to describe the game,
   `/setuserpic` for a bot avatar, `/setcommands` with:
   `start - Play Muse Tap`, `play - Open the game`, `help - How to play`.

Keep the token secret: it belongs only in Render's environment settings
(and your shell when running `setup_webhook.py`), never in code, GitHub,
or chat. If it ever leaks, @BotFather → `/revoke` issues a new one —
update `BOT_TOKEN` on Render and re-run `setup_webhook.py`.

## Game rules (server-enforced)

- Tap: +1 Spark per tap at level 0 (upgradeable), costs 1 energy.
- Energy: 1,000 max (upgradeable), refills 1/second.
- Idle income: upgrades add Sparks/hour; offline earnings capped at 3 hours.
- Daily bonus: once per UTC day, streak rewards 500 → 10,000 Sparks.
- Fortune wheel: one free spin every 6 hours, prizes 50–10,000 Sparks.
- Referral: inviter and new player both get 5,000 Sparks.
- Levels: Spark → Glow → Flame → Star → Comet → Nova → Nebula → Galaxy →
  Supernova → Muse Legend, based on lifetime Sparks earned.

The server is authoritative: balances, energy, cooldowns and prizes are all
decided server-side, and Telegram login data is cryptographically verified
when `BOT_TOKEN` is set.
