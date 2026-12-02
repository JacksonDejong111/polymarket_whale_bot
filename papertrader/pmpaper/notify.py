"""Telegram delivery. The only outbound write this package makes."""

import html
import time

import config
from pmpaper import http, log

LOGGER = log.get("notify")
API = "https://api.telegram.org/bot{token}/sendMessage"
MAX_LEN = 4000  # Telegram caps at 4096; leave headroom for the closing tags


def enabled():
    return bool(config.TELEGRAM_BOT_TOKEN and config.TELEGRAM_CHAT_ID)


def send(text, quiet=False):
    """Returns True on delivery. Never raises -- a notification failure must not
    take down the ledger, which is the part that must not lose data."""
    if not enabled():
        LOGGER.warning("telegram not configured; message dropped: %s", text[:120])
        return False
    url = API.format(token=config.TELEGRAM_BOT_TOKEN)
    for chunk in _split(text):
        try:
            r = http.post_form(url, {
                "chat_id": config.TELEGRAM_CHAT_ID,
                "text": chunk,
                "parse_mode": "HTML",
                "disable_web_page_preview": "true",
                "disable_notification": "true" if quiet else "false",
            })
            if not r.get("ok"):
                LOGGER.error("telegram rejected: %s", str(r)[:200])
                return False
        except Exception as e:
            LOGGER.error("telegram send failed: %s", e)
            return False
        time.sleep(0.05)
    return True


def _split(text):
    if len(text) <= MAX_LEN:
        return [text]
    out, cur = [], []
    n = 0
    for line in text.split("\n"):
        if n + len(line) + 1 > MAX_LEN and cur:
            out.append("\n".join(cur))
            cur, n = [], 0
        cur.append(line)
        n += len(line) + 1
    if cur:
        out.append("\n".join(cur))
    return out


def esc(s):
    return html.escape(str(s if s is not None else ""))


def short(wallet):
    return f"{wallet[:6]}…{wallet[-4:]}"


def money(v):
    if v is None:
        return "n/a"
    sign = "+" if v >= 0 else "−"
    return f"{sign}${abs(v):,.2f}"


def pct(v):
    if v is None:
        return "n/a"
    return f"{'+' if v >= 0 else '−'}{abs(v) * 100:.2f}%"
