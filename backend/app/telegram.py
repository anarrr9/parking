"""Telegram bildirişləri (opsional).

TELEGRAM_BOT_TOKEN və TELEGRAM_CHAT_ID mühit dəyişənləri təyin olunubsa
mesaj real göndərilir; yoxdursa loqa yazılır və False qaytarılır.
"""

import json
import logging
import os
import urllib.request

log = logging.getLogger("parking.telegram")


def send_telegram(text: str) -> bool:
    token = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    chat_id = (os.getenv("TELEGRAM_CHAT_ID") or "").strip()
    if not token or not chat_id:
        log.info("[TELEGRAM QOŞULMAYIB] %s", text)
        return False
    try:
        data = json.dumps({"chat_id": chat_id, "text": text}).encode("utf-8")
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/sendMessage",
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            return 200 <= resp.status < 300
    except Exception:
        log.exception("Telegram mesajı göndərilərkən xəta")
        return False
