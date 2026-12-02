"""Schedules and runs rebalance.py, and hot-reloads the wallet list.

Two things kept deliberately separate from the main loop:

  - The rebalance runs as a SUBPROCESS. It is a 30-45 minute job with a large
    working set, and it must not be able to stall the poll loop, leak memory
    into it, or take the ledger down if it crashes.

  - The wallet list is re-read from disk whenever the file changes, so a
    rebalance (or a hand edit, or a rollback from wallets_history/) takes effect
    without a restart and without interrupting open positions.

Positions belonging to a dropped wallet are intentionally left alone: you are
already in those trades, and they still settle normally. Only new copying stops.
"""

import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import config
from pmpaper import log, notify

LOGGER = log.get("rebalancer")
ROOT = Path(__file__).parent.parent


def _state():
    try:
        return json.loads(config.STATE_FILE.read_text())
    except (OSError, ValueError):
        return {}


def _save(d):
    config.STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    config.STATE_FILE.write_text(json.dumps(d, indent=1))


def last_rebalance_ts():
    return _state().get("last_rebalance_ts")


def mark_rebalanced(ok=True):
    s = _state()
    s["last_rebalance_ts"] = int(time.time())
    s["last_rebalance_ok"] = bool(ok)
    _save(s)


def seed_if_unset():
    """A fresh install has no rebalance history. Treat the wallet list as fresh
    rather than firing a rebalance in the first minute of the bot's life."""
    s = _state()
    if "last_rebalance_ts" not in s:
        s["last_rebalance_ts"] = int(time.time())
        s["last_rebalance_ok"] = True
        s["seeded"] = True
        _save(s)


def due(now=None):
    if not config.AUTO_REBALANCE:
        return False
    last = last_rebalance_ts()
    if last is None:
        return False
    now = now or time.time()
    if (now - last) < config.REBALANCE_DAYS * 86400:
        return False
    # Only start in the quiet hour, so the job cannot overlap the daily report.
    from pmpaper import report
    return report.local_now().hour == config.REBALANCE_HOUR


class Runner:
    """Runs at most one rebalance at a time, in the background."""

    def __init__(self):
        self._thread = None
        self._started = 0.0

    @property
    def running(self):
        return self._thread is not None and self._thread.is_alive()

    def start(self):
        if self.running:
            return False
        self._started = time.time()
        self._thread = threading.Thread(target=self._run, daemon=True, name="rebalance")
        self._thread.start()
        return True

    def _run(self):
        cmd = [sys.executable, str(ROOT / "rebalance.py"), "--apply",
               "--days", str(config.REBALANCE_LOOKBACK_DAYS)]
        LOGGER.info("starting rebalance: %s", " ".join(cmd))
        try:
            p = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                               timeout=config.REBALANCE_MAX_MINUTES * 60)
            ok = p.returncode == 0
            if not ok:
                tail = (p.stderr or p.stdout or "")[-600:]
                LOGGER.error("rebalance exited %s: %s", p.returncode, tail)
                notify.send("⚠️ <b>Rebalance failed</b>\n"
                            f"Exit {p.returncode}. The existing wallet list is unchanged.\n"
                            f"<pre>{notify.esc(tail[-400:])}</pre>")
            else:
                LOGGER.info("rebalance finished in %.0f min", (time.time() - self._started) / 60)
            mark_rebalanced(ok)
        except subprocess.TimeoutExpired:
            LOGGER.error("rebalance exceeded %d minutes, abandoned",
                         config.REBALANCE_MAX_MINUTES)
            notify.send(f"⚠️ <b>Rebalance timed out</b> after "
                        f"{config.REBALANCE_MAX_MINUTES} minutes. Wallet list unchanged; "
                        f"the partial run is resumable, so re-running continues it.")
            mark_rebalanced(False)
        except Exception as e:
            LOGGER.exception("rebalance crashed: %s", e)
            notify.send(f"⚠️ <b>Rebalance crashed</b>\n{notify.esc(str(e)[:300])}")
            mark_rebalanced(False)


class WalletList:
    """Wallet list with hot reload on file change."""

    def __init__(self):
        self._mtime = None
        self._wallets = []
        self.reload()

    def reload(self):
        try:
            mt = config.WALLETS_FILE.stat().st_mtime
        except OSError:
            return False
        if self._mtime is not None and mt == self._mtime:
            return False
        try:
            new = config.wallets()
        except Exception as e:
            LOGGER.error("wallets.json unreadable, keeping previous list: %s", e)
            return False
        if not new:
            LOGGER.error("wallets.json is empty, keeping previous list")
            return False
        old = set(self._wallets)
        first = self._mtime is None
        self._mtime = mt
        self._wallets = new
        if not first and set(new) != old:
            added = [w for w in new if w not in old]
            dropped = [w for w in old if w not in new]
            LOGGER.info("wallet list reloaded: +%d / -%d", len(added), len(dropped))
            return True
        return False

    @property
    def wallets(self):
        return list(self._wallets)
