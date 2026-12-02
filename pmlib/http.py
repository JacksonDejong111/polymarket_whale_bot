"""Rate-limited HTTP with retry. Every request and every failure is logged."""

import json
import random
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import config
from pmlib import log

LOGGER = log.get("http")
UA = "polymarket-skill-research/1.0"


class RateLimiter:
    def __init__(self, per_sec):
        self.interval = 1.0 / per_sec
        self.lock = threading.Lock()
        self.next_at = 0.0

    def wait(self):
        with self.lock:
            now = time.monotonic()
            if now < self.next_at:
                time.sleep(self.next_at - now)
                now = time.monotonic()
            self.next_at = now + self.interval


_limiters = {}


def _limiter(key, per_sec):
    if key not in _limiters:
        _limiters[key] = RateLimiter(per_sec)
    return _limiters[key]


def get_json(url, params=None, rate_key="default", per_sec=4.0, max_retries=5, timeout=90):
    if params:
        url = url + ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    lim = _limiter(rate_key, per_sec)
    last = None
    for attempt in range(max_retries):
        lim.wait()
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            body = e.read()[:300].decode(errors="replace")
            last = f"HTTP {e.code}: {body}"
            # 4xx other than 429 will not fix themselves
            if e.code != 429 and 400 <= e.code < 500:
                LOGGER.error("giving up %s -> %s", url[:160], last)
                raise
        except Exception as e:
            last = f"{type(e).__name__}: {e}"
        sleep = (config.RPC_BACKOFF_BASE ** attempt) + random.random()
        LOGGER.warning("retry %d/%d in %.1fs %s -> %s", attempt + 1, max_retries, sleep, url[:120], last)
        time.sleep(sleep)
    raise RuntimeError(f"exhausted retries for {url[:200]}: {last}")


def post_json(url, payload, rate_key="rpc", per_sec=4.0, max_retries=5, timeout=120):
    lim = _limiter(rate_key, per_sec)
    data = json.dumps(payload).encode()
    last = None
    for attempt in range(max_retries):
        lim.wait()
        try:
            req = urllib.request.Request(
                url, data=data, headers={"Content-Type": "application/json", "User-Agent": UA}
            )
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            body = e.read()[:300].decode(errors="replace")
            last = f"HTTP {e.code}: {body}"
        except Exception as e:
            last = f"{type(e).__name__}: {e}"
        sleep = (config.RPC_BACKOFF_BASE ** attempt) + random.random()
        LOGGER.warning("rpc retry %d/%d in %.1fs -> %s", attempt + 1, max_retries, sleep, last)
        time.sleep(sleep)
    raise RuntimeError(f"exhausted retries for {url}: {last}")
