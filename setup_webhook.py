#!/usr/bin/env python3
"""Register the Telegram webhook + chat menu button for Muse Tap.

Run once after the web service is deployed and WEBAPP_URL is known
(and again whenever WEBAPP_URL or WEBHOOK_SECRET changes):

  BOT_TOKEN=<token> WEBAPP_URL=https://muse-tap.onrender.com \
  WEBHOOK_SECRET=<long-random-secret> python3 setup_webhook.py

Add --dry-run to print what would be sent without calling Telegram.
The token is read from the environment and never printed.
Stdlib only.
"""

import json
import os
import sys
import urllib.error
import urllib.request

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
WEBAPP_URL = os.environ.get("WEBAPP_URL", "").strip().rstrip("/")
WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "").strip().strip("/")
API_BASE = os.environ.get(
    "TELEGRAM_API_BASE", "https://api.telegram.org").strip().rstrip("/")


def api_call(method, params):
    url = f"{API_BASE}/bot{BOT_TOKEN}/{method}"
    req = urllib.request.Request(
        url, data=json.dumps(params).encode(),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode())


def main():
    dry_run = "--dry-run" in sys.argv[1:]
    missing = [name for name, val in
               [("BOT_TOKEN", BOT_TOKEN), ("WEBAPP_URL", WEBAPP_URL),
                ("WEBHOOK_SECRET", WEBHOOK_SECRET)] if not val]
    if missing:
        print(f"Missing environment variable(s): {', '.join(missing)}",
              file=sys.stderr)
        return 1
    if not WEBAPP_URL.startswith("https://"):
        print("WEBAPP_URL must be a public https:// URL "
              "(Telegram requires HTTPS for webhooks and Mini Apps).",
              file=sys.stderr)
        return 1

    webhook_url = f"{WEBAPP_URL}/webhook/{WEBHOOK_SECRET}"
    calls = [
        ("setWebhook", {
            "url": webhook_url,
            "secret_token": WEBHOOK_SECRET,
            "allowed_updates": ["message"],
            "drop_pending_updates": True,
        }),
        ("setChatMenuButton", {
            "menu_button": {
                "type": "web_app",
                "text": "Play ✨",
                "web_app": {"url": WEBAPP_URL},
            },
        }),
    ]

    if dry_run:
        for method, params in calls:
            print(f"[dry-run] {method}: {json.dumps(params)}")
        return 0

    for method, params in calls:
        try:
            result = api_call(method, params)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            print(f"{method} failed: {exc}", file=sys.stderr)
            return 1
        print(f"{method}: {json.dumps(result)}")
        if not result.get("ok"):
            return 1

    info = api_call("getWebhookInfo", {})
    print(f"getWebhookInfo: {json.dumps(info)}")
    print("\nDone. Open the bot in Telegram and send /start to test.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
