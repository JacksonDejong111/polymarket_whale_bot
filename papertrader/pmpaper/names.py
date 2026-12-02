"""Human-readable wallet labels.

The trades feed already carries whatever display name a wallet has set on
Polymarket, so labels cost nothing extra to collect. They are cached in the
database rather than looked up on demand for two reasons: a notification must
never block on an HTTP call, and a name that later goes missing should keep
showing the last one observed instead of reverting to hex.

Names are attacker-controlled strings from a public API. Every render goes
through notify.esc -- an unbalanced tag in a display name would otherwise make
Telegram reject the whole message.
"""

import time

import config
from pmpaper import dataapi, log, notify

LOGGER = log.get("names")
MAX_LEN = 24
_CACHE = {}


def _key(w):
    return (w or "").lower()


def _clean(name, wallet):
    """Polymarket auto-assigns '<address>-<epoch>' to accounts that never chose a
    name. That is longer and less readable than the truncated address, so it is
    treated as no name at all."""
    n = (name or "").strip()
    if not n:
        return None
    if n.lower().startswith(_key(wallet)[:10]):
        return None
    return n[:MAX_LEN]


def record(con, wallet, name=None, pseudonym=None):
    """Store a label seen on a fill. Writes only when it changed."""
    n = _clean(name, wallet) or _clean(pseudonym, wallet)
    if not n or _CACHE.get(_key(wallet)) == n:
        return
    con.execute(
        """INSERT INTO wallet_names(wallet,name,updated) VALUES (?,?,?)
           ON CONFLICT(wallet) DO UPDATE SET name=excluded.name, updated=excluded.updated""",
        (_key(wallet), n, int(time.time())))
    con.commit()
    _CACHE[_key(wallet)] = n
    LOGGER.info("%s is %s", wallet[:10], n)


def observe(con, wallet, fill):
    """Pick the name off a fill row already fetched for other reasons."""
    if not isinstance(fill, dict):
        return
    if _key(fill.get("proxyWallet")) != _key(wallet):
        return
    record(con, wallet, fill.get("name"), fill.get("pseudonym"))


def load(con):
    _CACHE.clear()
    for r in con.execute("SELECT wallet,name FROM wallet_names").fetchall():
        if r["name"]:
            _CACHE[_key(r["wallet"])] = r["name"]
    return dict(_CACHE)


def refresh(con, wallets):
    """One cheap call per wallet so labels exist before the first fill lands."""
    load(con)
    for w in wallets:
        try:
            rows = dataapi.trades({"user": w, "limit": 1})
        except Exception as e:
            LOGGER.warning("name lookup failed for %s: %s", w[:10], e)
            continue
        if isinstance(rows, list) and rows:
            observe(con, w, rows[0])
    missing = [w for w in wallets if _key(w) not in _CACHE]
    if missing:
        LOGGER.info("%d wallet(s) have no display name, showing the address",
                    len(missing))
    return dict(_CACHE)


def known(wallet):
    return _CACHE.get(_key(wallet))


def label(wallet):
    """Name if we have one, truncated address otherwise."""
    return _CACHE.get(_key(wallet)) or notify.short(wallet or "")


def tag(wallet):
    """HTML-safe label for a message. Hex fallbacks stay monospaced so an
    unnamed wallet still reads as an address rather than as a nickname."""
    n = known(wallet)
    if n:
        return f"<b>{notify.esc(n)}</b>"
    return f"<code>{notify.esc(notify.short(wallet or ''))}</code>"
