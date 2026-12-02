"""Rate-limited HTTP with retry. Read-only: this package never POSTs anywhere
except Telegram."""

import json
import random
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import config
from pmpaper import log

LOGGER = log.get("http")
UA = "polymarket-paper-monitor/1.0"
_lock = threading.Lock()
_buckets = {}
# Endpoints that have just rate-limited us. While a key is cooling down every
# request on it crawls, which is the only thing that actually clears a 429 --
# retrying at the same rate just collects more of them.
_cooldown = {}
COOLDOWN_RATE = 0.5      # requests/sec while cooling
COOLDOWN_SECONDS = 300


def _throttle(key, per_sec):
    """Keyed rate limiter, so the rebalance can run faster than the poll loop
    without either one starving the other.

    Thread-safe: several worker threads share one bucket and take turns, which
    is what lets a threaded stage saturate the allowed rate instead of the
    single-request-at-a-time rate.
    """
    with _lock:
        now = time.monotonic()
        if _cooldown.get(key, 0.0) > now:
            per_sec = min(per_sec, COOLDOWN_RATE)
        nxt = _buckets.get(key, 0.0)
        wait = nxt - now
        _buckets[key] = max(now, nxt) + 1.0 / per_sec
    if wait > 0:
        time.sleep(wait)


def _penalise(key, seconds=COOLDOWN_SECONDS):
    with _lock:
        _cooldown[key] = max(_cooldown.get(key, 0.0), time.monotonic() + seconds)


def _retry_after(e):
    """Honour the server's own backoff instruction when it sends one."""
    try:
        v = e.headers.get("Retry-After")
    except Exception:
        return None
    if not v:
        return None
    try:
        return max(0.0, min(120.0, float(v)))
    except (TypeError, ValueError):
        return None


def get_json(url, params=None, per_sec=None, retries=None, rate_key="default",
             timeout=None):
    if params:
        url = url + ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    per_sec = per_sec or config.HTTP_RATE_LIMIT_PER_SEC
    retries = retries or config.HTTP_RETRIES
    timeout = timeout or config.HTTP_TIMEOUT
    last = None
    for attempt in range(retries):
        _throttle(rate_key, per_sec)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}"
            if e.code == 429:
                # Slow the whole key down, not just this call. The old backoff
                # peaked at ~17s across four tries, which a sustained limit
                # outlasts easily -- every retry then burned another request.
                _penalise(rate_key)
                nap = _retry_after(e) or min(120.0, 5.0 * (2 ** attempt))
                LOGGER.warning("rate limited on %s, backing off %.0fs "
                               "(attempt %d/%d)", rate_key, nap, attempt + 1, retries)
                time.sleep(nap + random.random())
                continue
            if 400 <= e.code < 500:
                # Carry the server's own explanation into the error, and so into
                # the Telegram alert. The v1 retirement reported only "HTTP Error
                # 410: Gone" for four days while the body said exactly what had
                # happened and where to go.
                try:
                    detail = e.read().decode(errors="replace")[:240].strip()
                except Exception:
                    detail = ""
                if detail:
                    e.msg = f"{e.msg}: {detail}"
                raise
        except Exception as e:
            last = f"{type(e).__name__}: {e}"
        time.sleep((1.7 ** attempt) + random.random())
    raise RuntimeError(f"{url[:120]} failed after {retries}: {last}")


def post_form(url, data, retries=3):
    body = urllib.parse.urlencode(data).encode()
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, data=body, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=config.HTTP_TIMEOUT) as r:
                return json.loads(r.read().decode())
        except Exception as e:
            last = f"{type(e).__name__}: {e}"
            time.sleep((1.7 ** attempt) + random.random())
    raise RuntimeError(f"post failed after {retries}: {last}")
