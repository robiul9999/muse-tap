#!/usr/bin/env python3
"""Muse Tap Telegram bot — long-polling, stdlib only.

Environment:
  BOT_TOKEN   Telegram bot token from @BotFather (required to run).
  WEBAPP_URL  Public HTTPS URL of the game (where server.py is hosted).

/start [ref_CODE]  -> welcome message + "Play Muse Tap" WebApp button.
                      A referral code is forwarded to the game as ?ref=CODE.
/play              -> same play button.
/help              -> how to play.
"""

import json
import os
import sys
import time
import urllib.error
import urllib.request

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
WEBAPP_URL = os.environ.get("WEBAPP_URL", "").strip()
API = "https://api.telegram.org/bot{token}/{method}"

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


def api_call(method, params=None, timeout=40):
    url = API.format(token=BOT_TOKEN, method=method)
    data = json.dumps(params or {}).encode()
    req = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def play_keyboard(ref_code=""):
    url = WEBAPP_URL
    if ref_code:
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}ref={ref_code}"
    return {"inline_keyboard": [[
        {"text": "✨ Play Muse Tap", "web_app": {"url": url}}
    ]]}


def handle_message(msg):
    chat_id = msg["chat"]["id"]
    text = (msg.get("text") or "").strip()
    if text.startswith("/start"):
        parts = text.split(maxsplit=1)
        ref = ""
        if len(parts) > 1 and parts[1].startswith("ref_"):
            ref = parts[1][4:]
        api_call("sendMessage", {
            "chat_id": chat_id, "text": WELCOME,
            "reply_markup": play_keyboard(ref),
        })
    elif text.startswith("/play"):
        api_call("sendMessage", {
            "chat_id": chat_id, "text": "Tap away! ✨",
            "reply_markup": play_keyboard(),
        })
    elif text.startswith("/help"):
        api_call("sendMessage", {
            "chat_id": chat_id, "text": HELP,
            "reply_markup": play_keyboard(),
        })
    else:
        api_call("sendMessage", {
            "chat_id": chat_id,
            "text": "Send /start to play Muse Tap ✨",
            "reply_markup": play_keyboard(),
        })


def main():
    if not BOT_TOKEN:
        print("BOT_TOKEN is not set. Create a bot with @BotFather and run:\n"
              "  BOT_TOKEN=<token> WEBAPP_URL=https://your-game-url python3 bot.py",
              file=sys.stderr)
        return 1
    if not WEBAPP_URL:
        print("WEBAPP_URL is not set (public HTTPS URL of the game).",
              file=sys.stderr)
        return 1

    me = api_call("getMe")["result"]
    print(f"Bot @{me.get('username')} running. Game: {WEBAPP_URL}", flush=True)

    offset = 0
    backoff = 1
    while True:
        try:
            resp = api_call("getUpdates",
                            {"offset": offset, "timeout": 30,
                             "allowed_updates": ["message"]},
                            timeout=40)
            backoff = 1
            for update in resp.get("result", []):
                offset = update["update_id"] + 1
                msg = update.get("message")
                if msg:
                    try:
                        handle_message(msg)
                    except Exception as exc:  # keep polling on per-message errors
                        print(f"handle_message error: {exc}", file=sys.stderr, flush=True)
        except KeyboardInterrupt:
            print("Bot stopped.")
            return 0
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            print(f"poll error: {exc} — retrying in {backoff}s",
                  file=sys.stderr, flush=True)
            time.sleep(backoff)
            backoff = min(backoff * 2, 60)


if __name__ == "__main__":
    sys.exit(main())
