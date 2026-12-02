"""Competitions the followed wallets have been losing money on.

At each ranking, the selected wallets' copyable positions that settled inside the
ranking window are grouped by competition, and any competition where they lost
money in aggregate is skipped -- provided it carried at least
COMPETITION_MIN_SHARE of that capital and COMPETITION_MIN_POSITIONS positions, so
a handful of trades cannot switch a league off. Re-tested across six re-ranking
schedules in the research (STRATEGY.md, sweep_candidates.py), it added about 0.9
points per 61 days on its own and about 3.7 alongside the losing-streak bench.

The list is decided when the wallet list is -- by rerank.py or rebalance.py -- and
written next to wallets.json, so it only changes at a re-rank. The bot re-reads
the file whenever it changes.
"""

import datetime as dt
import json
import os

import config
from pmpaper import log

LOGGER = log.get("competitions")
_state = {"mtime": None, "skip": frozenset()}


def of(slug):
    """Competition from a market slug; Polymarket encodes it as the prefix."""
    return str(slug or "").split("-")[0].lower()


def losers(rows):
    """Competitions to skip, from rows carrying slug, pnl and cap."""
    table = {}
    for r in rows:
        e = table.setdefault(of(r["slug"]), [0.0, 0.0, 0])
        e[0] += r["pnl"]
        e[1] += r["cap"]
        e[2] += 1
    total = sum(v[1] for v in table.values())
    if total <= 0:
        return {}
    return {k: {"pnl": round(p, 2), "capital": round(c, 2), "positions": n}
            for k, (p, c, n) in sorted(table.items())
            if k and p < 0 and c / total >= config.COMPETITION_MIN_SHARE
            and n >= config.COMPETITION_MIN_POSITIONS}


def _day(ts):
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%d")


def save(skip, lo, hi, source, considered):
    """Write the list atomically: the bot may be reading it mid-write."""
    doc = {
        "generated": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": source,
        "window": [_day(lo), _day(hi)],
        "rule": (f"the selected wallets lost money on it in the window, with at least "
                 f"{config.COMPETITION_MIN_SHARE:.0%} of copyable capital and "
                 f"{config.COMPETITION_MIN_POSITIONS} positions behind it"),
        "positions_considered": considered,
        "skip": skip,
    }
    path = config.SKIP_COMPETITIONS_FILE
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(doc, indent=1))
    os.replace(tmp, path)
    return path


def _load():
    path = config.SKIP_COMPETITIONS_FILE
    try:
        mt = path.stat().st_mtime
    except OSError:
        if _state["mtime"] is not None:
            LOGGER.warning("%s is gone; skipping no competitions", path.name)
        _state.update(mtime=None, skip=frozenset())
        return _state["skip"]
    if mt == _state["mtime"]:
        return _state["skip"]
    try:
        skip = frozenset(of(k) for k in (json.loads(path.read_text()).get("skip") or {}))
    except (OSError, ValueError, AttributeError) as e:
        LOGGER.error("%s unreadable, skipping no competitions: %s", path.name, e)
        skip = frozenset()
    _state.update(mtime=mt, skip=skip)
    LOGGER.info("competition skip list: %s", ", ".join(sorted(skip)) or "none")
    return skip


def skipped(slug):
    return bool(config.SKIP_LOSING_COMPETITIONS) and of(slug) in _load()


def current():
    return sorted(_load()) if config.SKIP_LOSING_COMPETITIONS else []
