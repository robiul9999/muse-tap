#!/usr/bin/env python3
"""Muse Tap — Telegram Mini App tap-to-earn game backend + bot webhook.

Stdlib only (http.server + sqlite3). No secrets in code:
  BOT_TOKEN      Telegram bot token. When set, Telegram initData is
                 HMAC-validated on every API call and the /webhook endpoint
                 can reply to bot commands. When unset, the server runs in
                 dev mode and accepts a dev user id so the game can be
                 previewed in a plain browser.
  BOT_USERNAME   Bot username without @, used to build referral links.
                 Default: coinrushes_bot (the production bot).
  WEBAPP_URL     Public HTTPS URL of this service, e.g.
                 https://muse-tap.onrender.com — used for the Play button
                 in bot replies. If unset, derived from the Host header.
  WEBHOOK_SECRET Secret for the Telegram webhook: it is both the last path
                 segment of POST /webhook/<secret> and the secret_token
                 Telegram echoes in the X-Telegram-Bot-Api-Secret-Token
                 header. Set a long random value (letters, digits, _ and -
                 only) in production; a built-in fallback path is used when
                 unset so local testing works, but do not rely on it live.
  PORT           Port to listen on (default 8000).
  DB_PATH        SQLite file path (default game.db next to this file).
  TELEGRAM_API_BASE  Override for tests only (default
                 https://api.telegram.org). Point at a local stub to
                 capture outbound Bot API calls without hitting Telegram.

The bot runs inside this same web service via webhook (single-service
hosting); bot.py long-polling remains as a fallback for local use.
The server is authoritative for balances, energy and idle income.
Coins ("Sparks") are in-game points only.
"""

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import string
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, quote, urlparse

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
BOT_USERNAME = os.environ.get("BOT_USERNAME", "coinrushes_bot").strip().lstrip("@") \
    or "coinrushes_bot"
WEBAPP_URL = os.environ.get("WEBAPP_URL", "").strip().rstrip("/")
# Fallback path segment so the webhook route exists in local testing.
# Production MUST set WEBHOOK_SECRET to its own long random value.
WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "").strip().strip("/") \
    or "mt-wh-9f27c1a4b8e64d0f3a5c7e91"
WEBHOOK_PATH = f"/webhook/{WEBHOOK_SECRET}"
TELEGRAM_API_BASE = os.environ.get(
    "TELEGRAM_API_BASE", "https://api.telegram.org").strip().rstrip("/")
PORT = int(os.environ.get("PORT", "8000"))
DB_PATH = os.environ.get("DB_PATH", os.path.join(BASE_DIR, "game.db"))

# ---------------------------------------------------------------- game rules
ENERGY_REGEN_PER_SEC = 1.0          # 1 energy per second
BASE_ENERGY_CAP = 1000
ENERGY_CAP_PER_LEVEL = 500
BASE_TAP_VALUE = 1
MAX_TAPS_PER_REQUEST = 100
IDLE_CAP_SECONDS = 3 * 3600         # offline earnings capped at 3 hours
REFERRAL_BONUS = 5000               # Sparks for referrer and new player
WHEEL_COOLDOWN_SECONDS = 6 * 3600   # one free spin every 6 hours

# id -> (name, icon, description, base_cost, cost_growth, effect_per_level)
# effect: tap_power = +Sparks per tap, energy_cap = +max energy,
#         idle items = +Sparks per hour
CATALOG = {
    "tap_power":    ("Stronger Spark", "👆", "+1 Spark per tap", 100, 1.8, 1),
    "energy_cap":   ("Bigger Battery", "🔋", "+500 max energy", 150, 1.8, 500),
    "spark_bot":    ("Spark Bot", "🤖", "+60 Sparks/hour", 500, 1.6, 60),
    "idea_factory": ("Idea Factory", "🏭", "+400 Sparks/hour", 3000, 1.65, 400),
    "muse_studio":  ("Muse Studio", "🎨", "+2,000 Sparks/hour", 15000, 1.7, 2000),
    "dream_lab":    ("Dream Lab", "🔮", "+10,000 Sparks/hour", 80000, 1.75, 10000),
    "galaxy_muse":  ("Galaxy Muse", "🌌", "+50,000 Sparks/hour", 400000, 1.8, 50000),
}
IDLE_ITEMS = [k for k in CATALOG if k not in ("tap_power", "energy_cap")]

# (total_earned threshold, level name)
LEVELS = [
    (0, "Spark"), (1_000, "Glow"), (5_000, "Flame"), (25_000, "Star"),
    (100_000, "Comet"), (500_000, "Nova"), (2_000_000, "Nebula"),
    (10_000_000, "Galaxy"), (50_000_000, "Supernova"), (250_000_000, "Muse Legend"),
]

DAILY_REWARDS = [500, 1000, 1500, 2500, 4000, 6000, 10000]  # by streak day 1..7+

# (prize, weight) — order matches the wheel segments in the frontend
WHEEL_PRIZES = [(50, 30), (100, 25), (250, 18), (500, 12),
                (1000, 8), (2500, 4), (5000, 2), (10000, 1)]


def upgrade_cost(item_id, level):
    _, _, _, base, growth, _ = CATALOG[item_id]
    return int(base * (growth ** level))


def level_info(total_earned):
    idx = 0
    for i, (threshold, _) in enumerate(LEVELS):
        if total_earned >= threshold:
            idx = i
    name = LEVELS[idx][1]
    if idx + 1 < len(LEVELS):
        cur, nxt = LEVELS[idx][0], LEVELS[idx + 1][0]
        progress = (total_earned - cur) / (nxt - cur) if nxt > cur else 1.0
        next_at = nxt
    else:
        progress, next_at = 1.0, None
    return {"level": idx + 1, "name": name, "progress": round(progress, 4),
            "next_at": next_at}


# ---------------------------------------------------------------- database
_lock = threading.Lock()
_conn = sqlite3.connect(DB_PATH, check_same_thread=False)
_conn.row_factory = sqlite3.Row
_conn.executescript("""
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    username TEXT DEFAULT '',
    first_name TEXT DEFAULT '',
    balance INTEGER DEFAULT 0,
    total_earned INTEGER DEFAULT 0,
    tap_level INTEGER DEFAULT 0,
    energy_cap_level INTEGER DEFAULT 0,
    energy REAL DEFAULT 1000,
    last_seen REAL DEFAULT 0,
    last_daily TEXT DEFAULT '',
    daily_streak INTEGER DEFAULT 0,
    wheel_last REAL DEFAULT 0,
    ref_code TEXT UNIQUE,
    referred_by TEXT DEFAULT '',
    created_at REAL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS items (
    user_id TEXT NOT NULL,
    item_id TEXT NOT NULL,
    level INTEGER DEFAULT 0,
    PRIMARY KEY (user_id, item_id)
);
""")
_conn.commit()


def _new_ref_code():
    alphabet = string.ascii_lowercase + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(8))


def get_items(user_id):
    rows = _conn.execute(
        "SELECT item_id, level FROM items WHERE user_id = ?", (user_id,)).fetchall()
    return {r["item_id"]: r["level"] for r in rows}


def tap_value(user):
    return BASE_TAP_VALUE + user["tap_level"] * CATALOG["tap_power"][5]


def energy_cap(user):
    return BASE_ENERGY_CAP + user["energy_cap_level"] * ENERGY_CAP_PER_LEVEL


def profit_per_hour(items):
    return sum(items.get(i, 0) * CATALOG[i][5] for i in IDLE_ITEMS)


def get_or_create_user(user_id, username="", first_name="", ref_code=""):
    """Fetch the user, creating the account (and paying referral bonuses)
    on first sight. Returns (row, created_bool)."""
    row = _conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    if row is not None:
        if (username and username != row["username"]) or \
           (first_name and first_name != row["first_name"]):
            _conn.execute("UPDATE users SET username = ?, first_name = ? WHERE id = ?",
                          (username or row["username"],
                           first_name or row["first_name"], user_id))
            _conn.commit()
            row = _conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return row, False

    now = time.time()
    code = _new_ref_code()
    while _conn.execute("SELECT 1 FROM users WHERE ref_code = ?", (code,)).fetchone():
        code = _new_ref_code()

    referred_by, bonus = "", 0
    if ref_code:
        ref = _conn.execute("SELECT * FROM users WHERE ref_code = ?",
                            (ref_code,)).fetchone()
        if ref is not None and ref["id"] != user_id:
            referred_by, bonus = ref["id"], REFERRAL_BONUS
            _conn.execute(
                "UPDATE users SET balance = balance + ?, total_earned = total_earned + ? "
                "WHERE id = ?", (REFERRAL_BONUS, REFERRAL_BONUS, ref["id"]))

    _conn.execute(
        "INSERT INTO users (id, username, first_name, balance, total_earned, energy, "
        "last_seen, ref_code, referred_by, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (user_id, username, first_name, bonus, bonus, BASE_ENERGY_CAP,
         now, code, referred_by, now))
    _conn.commit()
    return _conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone(), True


def apply_idle_and_regen(user, items, now=None):
    """Credit idle earnings (capped) and regenerate energy since last_seen.
    Persists and returns (fresh_row, idle_earned)."""
    now = now or time.time()
    elapsed = max(0.0, now - (user["last_seen"] or now))
    idle_seconds = min(elapsed, IDLE_CAP_SECONDS)
    idle_earned = int(profit_per_hour(items) * idle_seconds / 3600)
    energy = min(energy_cap(user), user["energy"] + elapsed * ENERGY_REGEN_PER_SEC)
    _conn.execute(
        "UPDATE users SET balance = balance + ?, total_earned = total_earned + ?, "
        "energy = ?, last_seen = ? WHERE id = ?",
        (idle_earned, idle_earned, energy, now, user["id"]))
    _conn.commit()
    fresh = _conn.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
    return fresh, idle_earned


def save_user(user_id, **fields):
    cols = ", ".join(f"{k} = ?" for k in fields)
    _conn.execute(f"UPDATE users SET {cols} WHERE id = ?",
                  (*fields.values(), user_id))
    _conn.commit()
    return _conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()


def daily_status(user):
    today = datetime.now(timezone.utc).date()
    last = user["last_daily"]
    available = last != today.isoformat()
    streak = user["daily_streak"]
    if last == (today - timedelta(days=1)).isoformat():
        next_streak = streak + 1
    elif available:
        next_streak = 1
    else:
        next_streak = streak
    reward = DAILY_REWARDS[min(next_streak, len(DAILY_REWARDS)) - 1] if available else 0
    return {"available": available, "streak": streak,
            "next_streak": next_streak, "next_reward": reward}


def state_payload(user, items, idle_earned=0):
    invited = _conn.execute(
        "SELECT COUNT(*) AS c FROM users WHERE referred_by = ?",
        (user["id"],)).fetchone()["c"]
    wheel_ready_in = max(0, int(user["wheel_last"] + WHEEL_COOLDOWN_SECONDS - time.time()))
    upgrades = []
    for item_id, (name, icon, desc, _base, _growth, _eff) in CATALOG.items():
        if item_id == "tap_power":
            level = user["tap_level"]
        elif item_id == "energy_cap":
            level = user["energy_cap_level"]
        else:
            level = items.get(item_id, 0)
        upgrades.append({
            "id": item_id, "name": name, "icon": icon, "desc": desc,
            "level": level, "cost": upgrade_cost(item_id, level),
            "kind": "tap" if item_id == "tap_power" else
                    "energy" if item_id == "energy_cap" else "idle",
        })
    bot = BOT_USERNAME
    return {
        "user": {"id": user["id"], "username": user["username"],
                 "first_name": user["first_name"]},
        "balance": user["balance"],
        "total_earned": user["total_earned"],
        "level": level_info(user["total_earned"]),
        "tap_value": tap_value(user),
        "energy": int(user["energy"]),
        "energy_cap": energy_cap(user),
        "profit_per_hour": profit_per_hour(items),
        "idle_earned": idle_earned,
        "upgrades": upgrades,
        "daily": daily_status(user),
        "wheel": {"available": wheel_ready_in == 0,
                  "next_in_seconds": wheel_ready_in,
                  "prizes": [p for p, _ in WHEEL_PRIZES]},
        "referral": {
            "code": user["ref_code"],
            "link": f"https://t.me/{bot}?start=ref_{user['ref_code']}",
            "invited": invited,
            "bonus": REFERRAL_BONUS,
        },
        "bot_username": bot,
        "dev_mode": not BOT_TOKEN,
    }


# ---------------------------------------------------------------- auth
def validate_init_data(init_data):
    """Validate Telegram WebApp initData HMAC-SHA256. Returns dict or None."""
    try:
        pairs = dict(parse_qsl(init_data, keep_blank_values=True))
        received_hash = pairs.pop("hash", "")
        if not received_hash:
            return None
        data_check = "\n".join(f"{k}={pairs[k]}" for k in sorted(pairs))
        secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
        calc = hmac.new(secret, data_check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calc, received_hash):
            return None
        return pairs
    except Exception:
        return None


def authenticate(handler, query):
    """Returns (user_id, username, first_name, ref_code) or None if rejected."""
    init_data = handler.headers.get("X-Telegram-Init-Data", "")
    if BOT_TOKEN:
        if not init_data:
            return None
        pairs = validate_init_data(init_data)
        if pairs is None:
            return None
        try:
            tg_user = json.loads(pairs.get("user", "{}"))
        except json.JSONDecodeError:
            return None
        if not tg_user.get("id"):
            return None
        ref = ""
        start_param = pairs.get("start_param", "")
        if start_param.startswith("ref_"):
            ref = start_param[4:]
        return (str(tg_user["id"]), tg_user.get("username", ""),
                tg_user.get("first_name", ""), ref)
    # Dev mode: no token configured, accept a test user id.
    dev_id = handler.headers.get("X-Dev-User", "") or query.get("dev_user", [""])[0]
    dev_id = (dev_id or "dev1").strip()[:64] or "dev1"
    return (f"dev:{dev_id}", dev_id, dev_id, "")


# ---------------------------------------------------------------- bot webhook
# Keep these texts in sync with bot.py (the long-polling fallback).
WELCOME = (
    "✨ Welcome to Muse Tap! ✨\n\n"
    "Tap the glowing Muse orb to earn Sparks, buy upgrades so Sparks "
    "keep flowing while you're away, spin the fortune wheel, claim your "
    "daily bonus and invite friends for extra Sparks.\n\n"
    "Tap the button below to start playing 👇"
)
HELP = (
    "How to play Muse Tap ✨\n\n"
    "👆 Tap the orb — each tap earns Sparks (uses 1 energy).\n"
    "🔋 Energy refills over time; upgrade it for a bigger battery.\n"
    "🤖 Buy upgrades to earn Sparks per hour, even offline (up to 3h).\n"
    "🎁 Claim a daily bonus every day — streaks pay more.\n"
    "🎡 Spin the fortune wheel for a free prize every 6 hours.\n"
    "👥 Invite friends with your referral link — you both get 5,000 Sparks.\n\n"
    "Sparks are in-game points for fun and leaderboard glory."
)


def bot_api_call(method, params):
    """POST to the Telegram Bot API. Returns True on HTTP success.
    Never raises and never logs the token."""
    if not BOT_TOKEN:
        print(f"webhook: BOT_TOKEN unset, skipping {method}", flush=True)
        return False
    url = f"{TELEGRAM_API_BASE}/bot{BOT_TOKEN}/{method}"
    req = urllib.request.Request(
        url, data=json.dumps(params).encode(),
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            resp.read()
        return True
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        print(f"webhook: {method} failed: {exc}", flush=True)
        return False


def play_keyboard(webapp_url, ref_code=""):
    url = webapp_url
    if ref_code:
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}ref={quote(ref_code, safe='')}"
    return {"inline_keyboard": [[
        {"text": "✨ Play Muse Tap", "web_app": {"url": url}}
    ]]}


def handle_telegram_update(update, webapp_url):
    """Handle one Telegram update dict (message commands only)."""
    msg = update.get("message") or {}
    chat = msg.get("chat") or {}
    chat_id = chat.get("id")
    text = (msg.get("text") or "").strip()
    if chat_id is None or not text:
        return
    parts = text.split(maxsplit=1)
    command = parts[0].lower().split("@", 1)[0]  # /start@coinrushes_bot -> /start
    payload = parts[1].strip() if len(parts) > 1 else ""

    ref_code = ""
    if command == "/start" and payload:
        ref_code = payload[4:] if payload.startswith("ref_") else payload
        ref_code = ref_code[:64]

    if command == "/start":
        reply = WELCOME
    elif command == "/play":
        reply = "Tap away! ✨"
    elif command == "/help":
        reply = HELP
    else:
        reply = "Send /start to play Muse Tap ✨"

    if chat.get("type", "private") != "private":
        # WebApp buttons only work in private chats; send a deep link instead.
        link = f"https://t.me/{BOT_USERNAME}?start=" + (
            f"ref_{ref_code}" if ref_code else "play")
        bot_api_call("sendMessage",
                     {"chat_id": chat_id, "text": f"{reply}\n\n👉 {link}"})
        return
    bot_api_call("sendMessage", {
        "chat_id": chat_id, "text": reply,
        "reply_markup": play_keyboard(webapp_url, ref_code),
    })


# ---------------------------------------------------------------- http layer
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # keep logs quiet
        pass

    def _send_json(self, obj, status=200):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers",
                         "Content-Type, X-Telegram-Init-Data, X-Dev-User")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path, content_type):
        try:
            with open(path, "rb") as fh:
                body = fh.read()
        except OSError:
            return self._send_json({"error": "not found"}, 404)
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers",
                         "Content-Type, X-Telegram-Init-Data, X-Dev-User")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _read_json_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        try:
            return json.loads(self.rfile.read(length) or b"{}")
        except (json.JSONDecodeError, ValueError):
            return {}

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = dict(parse_qsl(parsed.query))
        query = {k: [v] for k, v in query.items()}
        if path in ("/", "/index.html"):
            return self._send_file(os.path.join(BASE_DIR, "index.html"),
                                   "text/html; charset=utf-8")
        if path == "/healthz":
            return self._send_json({"ok": True})
        if path == "/api/state":
            return self._api_state(query)
        if path == "/api/leaderboard":
            return self._api_leaderboard(query)
        return self._send_json({"error": "not found"}, 404)

    def do_POST(self):
        path = urlparse(self.path).path.rstrip("/") or "/"
        body = self._read_json_body()
        if path == WEBHOOK_PATH:
            return self._webhook(body)
        routes = {
            "/api/tap": self._api_tap,
            "/api/upgrade": self._api_upgrade,
            "/api/daily": self._api_daily,
            "/api/wheel": self._api_wheel,
        }
        handler = routes.get(path)
        if handler is None:
            return self._send_json({"error": "not found"}, 404)
        return handler(body)

    # ---- helpers
    def _auth_user(self, query=None, body=None):
        """Authenticate + load user with idle/regen applied.
        Returns (user, items, idle_earned) or sends 401 and returns None."""
        auth = authenticate(self, query or {})
        if auth is None:
            self._send_json({"error": "unauthorized"}, 401)
            return None
        user_id, username, first_name, ref = auth
        if body and body.get("ref"):
            ref = str(body["ref"])[:32]
        if query and query.get("ref"):
            ref = query["ref"][0][:32]
        if ref.startswith("ref_"):
            ref = ref[4:]
        with _lock:
            user, _created = get_or_create_user(user_id, username, first_name, ref)
            items = get_items(user_id)
            user, idle = apply_idle_and_regen(user, items)
        return user, items, idle

    # ---- telegram webhook
    def _webhook(self, update):
        # Telegram echoes the secret_token from setWebhook in this header.
        # When WEBHOOK_SECRET is configured, require an exact match.
        if os.environ.get("WEBHOOK_SECRET", "").strip():
            given = self.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
            if not hmac.compare_digest(given, WEBHOOK_SECRET):
                return self._send_json({"ok": False, "error": "bad secret"}, 403)
        webapp_url = WEBAPP_URL or f"https://{self.headers.get('Host', '')}"
        try:
            handle_telegram_update(update if isinstance(update, dict) else {},
                                   webapp_url)
        except Exception as exc:  # never make Telegram retry-storm us
            print(f"webhook: handler error: {exc}", flush=True)
        return self._send_json({"ok": True})

    # ---- endpoints
    def _api_state(self, query):
        got = self._auth_user(query=query)
        if got is None:
            return
        user, items, idle = got
        with _lock:
            payload = state_payload(user, items, idle)
        self._send_json(payload)

    def _api_tap(self, body):
        got = self._auth_user(body=body)
        if got is None:
            return
        user, items, _idle = got
        try:
            count = int(body.get("count", 1))
        except (TypeError, ValueError):
            count = 1
        count = max(0, min(count, MAX_TAPS_PER_REQUEST))
        with _lock:
            accepted = min(count, int(user["energy"]))
            earned = accepted * tap_value(user)
            user = save_user(
                user["id"],
                balance=user["balance"] + earned,
                total_earned=user["total_earned"] + earned,
                energy=user["energy"] - accepted,
                last_seen=time.time())
            payload = state_payload(user, items)
        payload["accepted"] = accepted
        payload["earned"] = earned
        self._send_json(payload)

    def _api_upgrade(self, body):
        got = self._auth_user(body=body)
        if got is None:
            return
        user, items, _idle = got
        item_id = str(body.get("item_id", ""))
        if item_id not in CATALOG:
            return self._send_json({"error": "unknown item"}, 400)
        with _lock:
            if item_id == "tap_power":
                level = user["tap_level"]
            elif item_id == "energy_cap":
                level = user["energy_cap_level"]
            else:
                level = items.get(item_id, 0)
            cost = upgrade_cost(item_id, level)
            if user["balance"] < cost:
                payload = state_payload(user, items)
                payload["error"] = "not enough Sparks"
                return self._send_json(payload, 400)
            fields = {"balance": user["balance"] - cost, "last_seen": time.time()}
            if item_id == "tap_power":
                fields["tap_level"] = level + 1
            elif item_id == "energy_cap":
                fields["energy_cap_level"] = level + 1
                fields["energy"] = user["energy"] + ENERGY_CAP_PER_LEVEL
            else:
                _conn.execute(
                    "INSERT INTO items (user_id, item_id, level) VALUES (?,?,?) "
                    "ON CONFLICT(user_id, item_id) DO UPDATE SET level = excluded.level",
                    (user["id"], item_id, level + 1))
                _conn.commit()
                items[item_id] = level + 1
            user = save_user(user["id"], **fields)
            payload = state_payload(user, items)
        payload["upgraded"] = item_id
        payload["cost"] = cost
        self._send_json(payload)

    def _api_daily(self, body):
        got = self._auth_user(body=body)
        if got is None:
            return
        user, items, _idle = got
        status = daily_status(user)
        if not status["available"]:
            payload = state_payload(user, items)
            payload["error"] = "already claimed today"
            return self._send_json(payload, 400)
        today = datetime.now(timezone.utc).date().isoformat()
        reward = status["next_reward"]
        with _lock:
            user = save_user(
                user["id"],
                balance=user["balance"] + reward,
                total_earned=user["total_earned"] + reward,
                last_daily=today,
                daily_streak=status["next_streak"],
                last_seen=time.time())
            payload = state_payload(user, items)
        payload["reward"] = reward
        payload["streak"] = status["next_streak"]
        self._send_json(payload)

    def _api_wheel(self, body):
        got = self._auth_user(body=body)
        if got is None:
            return
        user, items, _idle = got
        now = time.time()
        if now < user["wheel_last"] + WHEEL_COOLDOWN_SECONDS:
            payload = state_payload(user, items)
            payload["error"] = "wheel on cooldown"
            return self._send_json(payload, 400)
        total_weight = sum(w for _, w in WHEEL_PRIZES)
        roll = secrets.randbelow(total_weight)
        index, acc = 0, 0
        for i, (_prize, weight) in enumerate(WHEEL_PRIZES):
            acc += weight
            if roll < acc:
                index = i
                break
        prize = WHEEL_PRIZES[index][0]
        with _lock:
            user = save_user(
                user["id"],
                balance=user["balance"] + prize,
                total_earned=user["total_earned"] + prize,
                wheel_last=now,
                last_seen=now)
            payload = state_payload(user, items)
        payload["prize"] = prize
        payload["segment"] = index
        self._send_json(payload)

    def _api_leaderboard(self, query):
        got = self._auth_user(query=query)
        if got is None:
            return
        user, _items, _idle = got
        with _lock:
            rows = _conn.execute(
                "SELECT id, username, first_name, balance, total_earned FROM users "
                "ORDER BY total_earned DESC LIMIT 50").fetchall()
            rank_row = _conn.execute(
                "SELECT COUNT(*) AS c FROM users WHERE total_earned > ?",
                (user["total_earned"],)).fetchone()
        board = []
        for i, r in enumerate(rows):
            name = r["first_name"] or r["username"] or "Player"
            board.append({
                "rank": i + 1, "name": name, "balance": r["balance"],
                "total_earned": r["total_earned"],
                "level": level_info(r["total_earned"])["level"],
                "is_you": r["id"] == user["id"],
            })
        self._send_json({"leaderboard": board, "your_rank": rank_row["c"] + 1})


def main():
    mode = "Telegram auth ON" if BOT_TOKEN else "DEV MODE (no BOT_TOKEN)"
    print(f"Muse Tap server on port {PORT} — {mode}, db={DB_PATH}, "
          f"bot=@{BOT_USERNAME}, webhook={'on' if BOT_TOKEN else 'no token'}",
          flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
