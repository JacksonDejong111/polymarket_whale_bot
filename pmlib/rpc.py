"""Polygon RPC access with a guard against silent log truncation.

Tenderly was observed returning 49 logs for a 1,000,000-block range whose true
content was 72,207 logs, with no error of any kind. Requests are therefore
always chunked to config.RPC_MAX_BLOCK_SPAN, and a sampled fraction of chunks is
re-fetched as two halves and compared. A mismatch means the provider is lying
and the run aborts rather than writing a quietly incomplete panel.
"""

import itertools
import random

import config
from pmlib import http, log

LOGGER = log.get("rpc")

_rr_idx = itertools.count()


class TruncationError(RuntimeError):
    pass


def _call(method, params, endpoint=None):
    """Try each endpoint before giving up.

    Providers fail in provider-specific ways -- drpc rejects some ranges with
    'ranges over 10000 blocks are not supported' even when the range is well
    under 10,000 -- so retrying the same URL just burns the retry budget on a
    provider that will keep refusing. Rotate instead, and only raise once every
    endpoint has refused.
    """
    payload = {"jsonrpc": "2.0", "method": method, "params": params, "id": 1}
    urls = [endpoint] if endpoint else list(config.RPC_ENDPOINTS)
    if not endpoint:
        # start at a rotating offset so load is spread across endpoints
        start = next(_rr_idx) % len(urls)
        urls = urls[start:] + urls[:start]
    last = None
    for url in urls:
        try:
            r = http.post_json(
                url, payload, rate_key=f"rpc:{url}", per_sec=config.RPC_RATE_LIMIT_PER_SEC,
                max_retries=2,
            )
        except Exception as e:
            last = f"{url}: {e}"
            continue
        if "error" in r:
            last = f"{url} {method} -> {r['error']}"
            continue
        return r["result"]
    raise RuntimeError(f"all RPC endpoints failed for {method}: {last}")


def block_number():
    return int(_call("eth_blockNumber", []), 16)


def get_block_timestamp(block):
    b = _call("eth_getBlockByNumber", [hex(block), False])
    return int(b["timestamp"], 16)


def get_receipt(tx_hash):
    return _call("eth_getTransactionReceipt", [tx_hash])


def _raw_logs(address, topics, lo, hi, endpoint=None):
    f = {"fromBlock": hex(lo), "toBlock": hex(hi)}
    if address:
        f["address"] = address
    if topics:
        f["topics"] = topics
    return _call("eth_getLogs", [f], endpoint)


def get_logs(address, topics, from_block, to_block, audit_rate=0.02):
    """Chunked eth_getLogs. Returns all matching logs in [from_block, to_block]."""
    span = config.RPC_MAX_BLOCK_SPAN
    out = []
    lo = from_block
    while lo <= to_block:
        hi = min(lo + span - 1, to_block)
        logs = _raw_logs(address, topics, lo, hi)

        if config.RPC_TRUNCATION_GUARD and random.random() < audit_rate and hi > lo:
            mid = (lo + hi) // 2
            a = _raw_logs(address, topics, lo, mid)
            b = _raw_logs(address, topics, mid + 1, hi)
            if len(a) + len(b) != len(logs):
                raise TruncationError(
                    f"provider truncation: [{lo},{hi}] returned {len(logs)} but "
                    f"halves returned {len(a)}+{len(b)}={len(a) + len(b)}. "
                    f"Lower config.RPC_MAX_BLOCK_SPAN."
                )
            LOGGER.debug("audit ok [%d,%d] n=%d", lo, hi, len(logs))

        out.extend(logs)
        lo = hi + 1
    return out


def get_logs_for_wallet(wallet, topic0, address, from_block, to_block, role):
    """role is 'maker' or 'taker'. maker/taker are indexed on OrderFilled."""
    pad = "0x" + "0" * 24 + wallet.lower().replace("0x", "")
    if role == "maker":
        topics = [topic0, None, pad]
    elif role == "taker":
        topics = [topic0, None, None, pad]
    else:
        raise ValueError(role)
    return get_logs(address, topics, from_block, to_block)


def ts_to_block(ts, lo=None, hi=None):
    """Binary search a block by timestamp. Cached callers should memoise."""
    lo = lo if lo is not None else config.BLOCK_WINDOW_START
    hi = hi if hi is not None else block_number()
    while lo < hi - 1:
        mid = (lo + hi) // 2
        if get_block_timestamp(mid) < ts:
            lo = mid
        else:
            hi = mid
    return hi


def block_to_ts_approx(block):
    """Linear interpolation off the verified boundary points. Good to ~minutes."""
    b0, t0 = config.BLOCK_WINDOW_START, config.WINDOW_START_TS
    b1, t1 = config.BLOCK_WINDOW_END, config.WINDOW_END_TS
    return int(t0 + (block - b0) * (t1 - t0) / (b1 - b0))
