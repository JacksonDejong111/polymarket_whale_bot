"""Re-run the Step 0 verification checks against the live APIs.

Every claim in DATA_ACCESS.md is asserted here. Run this before trusting a result
produced weeks later -- Polymarket changed its exchange contracts, collateral
token and fee schedule once already inside the study window, and the data API's
documented limits did not match its live behaviour even on the day this was
written.

    python tools/verify_data_access.py

Exits non-zero if any check fails.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config
from pmlib import decode, http, rpc

RESULTS = []


def check(name, fn):
    try:
        ok, detail = fn()
    except Exception as e:
        ok, detail = False, f"{type(e).__name__}: {e}"
    RESULTS.append((name, ok, detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}: {detail}")
    return ok


def c_trades_shape():
    d = http.get_json(f"{config.DATA_API}/trades", {"limit": 1}, rate_key="v", per_sec=4)
    need = {"proxyWallet", "side", "asset", "conditionId", "size", "price",
            "timestamp", "transactionHash", "outcome"}
    missing = need - set(d[0])
    return not missing, f"all required fields present" if not missing else f"MISSING {missing}"


def c_trades_no_maker_field():
    d = http.get_json(f"{config.DATA_API}/trades", {"limit": 1}, rate_key="v", per_sec=4)
    leaked = {k for k in d[0] if "maker" in k.lower() or "taker" in k.lower() or k == "fee"}
    return not leaked, ("no maker/taker/fee field, as expected"
                        if not leaked else f"UNEXPECTED fields now present: {leaked}")


def c_offset_cap():
    # The client raises on 4xx, and the ceiling is enforced *as* a 400, so the
    # rejection arrives as an exception rather than an error body.
    import urllib.error
    try:
        d = http.get_json(f"{config.DATA_API}/trades",
                          {"limit": 10, "offset": config.DATA_API_MAX_OFFSET + 10000},
                          rate_key="v", per_sec=4, max_retries=1)
    except urllib.error.HTTPError as e:
        return True, f"offset beyond {config.DATA_API_MAX_OFFSET} rejected with HTTP {e.code}"
    except Exception as e:
        return False, f"unexpected failure: {type(e).__name__}: {e}"
    if isinstance(d, dict) and "error" in d:
        return True, f"offset beyond {config.DATA_API_MAX_OFFSET} rejected: {d.get('error')}"
    return False, "offset cap NO LONGER ENFORCED -- collection can page deeper than 10,000"


def c_time_filter_still_ignored():
    a = http.get_json(f"{config.DATA_API}/trades", {"limit": 5, "from": 1700000000}, rate_key="v", per_sec=4)
    b = http.get_json(f"{config.DATA_API}/trades", {"limit": 5, "before": 1700000000}, rate_key="v", per_sec=4)
    same = [x["transactionHash"] for x in a] == [x["transactionHash"] for x in b]
    return same, ("from/before still ignored (identical responses)" if same
                  else "TIME FILTERING MAY NOW WORK -- revisit the 10k ceiling workaround")


def c_topics_match():
    from eth_hash.auto import keccak
    v1 = "0x" + keccak(b"OrderFilled(bytes32,address,address,uint256,uint256,uint256,uint256,uint256)").hex()
    v2 = "0x" + keccak(b"OrderFilled(bytes32,address,address,uint8,uint256,uint256,uint256,uint256,bytes32,bytes32)").hex()
    ok = v1 == config.TOPIC_ORDER_FILLED_V1 and v2 == config.TOPIC_ORDER_FILLED_V2
    return ok, "V1/V2 topic hashes match config" if ok else f"MISMATCH v1={v1} v2={v2}"


def c_archive_depth():
    logs = rpc.get_logs(config.EXCHANGE_V1, [config.TOPIC_ORDER_FILLED_V1],
                        config.BLOCK_WINDOW_START, config.BLOCK_WINDOW_START + 300)
    return len(logs) > 0, f"{len(logs)} V1 logs at window start block {config.BLOCK_WINDOW_START}"


def c_truncation_guard():
    """The guard must actually fire on a provider that truncates."""
    head = rpc.block_number()
    lo, hi = head - 40, head - 1
    full = rpc._raw_logs(config.EXCHANGE_V2, [config.TOPIC_ORDER_FILLED_V2], lo, hi)
    mid = (lo + hi) // 2
    a = rpc._raw_logs(config.EXCHANGE_V2, [config.TOPIC_ORDER_FILLED_V2], lo, mid)
    b = rpc._raw_logs(config.EXCHANGE_V2, [config.TOPIC_ORDER_FILLED_V2], mid + 1, hi)
    ok = len(full) == len(a) + len(b)
    return ok, (f"chunk consistency holds at span {hi - lo} ({len(full)} = {len(a)}+{len(b)})"
                if ok else f"PROVIDER TRUNCATING: {len(full)} != {len(a)}+{len(b)}")


def c_maker_taker_sentinel():
    """The taker's aggregate row must have taker == the emitting contract."""
    head = rpc.block_number()
    logs = rpc.get_logs(config.EXCHANGE_V2, [config.TOPIC_ORDER_FILLED_V2], head - 40, head - 1)
    by_tx = {}
    for l in logs:
        by_tx.setdefault(l["transactionHash"], []).append(l)
    multi = [v for v in by_tx.values() if len(v) > 3]
    if not multi:
        return False, "no multi-fill transaction found to test"
    rows = [decode.decode(l) for l in multi[0]]
    rows = [r for r in rows if r]
    takers = [r for r in rows if not r["is_maker"]]
    ok = len(takers) >= 1 and len(takers) < len(rows)
    return ok, (f"{len(rows)} fills in tx -> {len(takers)} taker row(s), {len(rows) - len(takers)} maker"
                if ok else f"UNEXPECTED: {len(takers)} takers of {len(rows)} rows")


def c_fee_formula():
    """fee == rate * (p*(1-p))**exponent * size for taker fills."""
    head = rpc.block_number()
    logs = rpc.get_logs(config.EXCHANGE_V2, [config.TOPIC_ORDER_FILLED_V2], head - 60, head - 1)
    fills = [f for f in (decode.decode(l) for l in logs) if f and f["fee"] > 0]
    tested = errs = 0
    for f in fills:
        d = http.get_json(f"{config.GAMMA_API}/markets",
                          {"clob_token_ids": f["token_id"], "limit": 1}, rate_key="v", per_sec=6)
        m = d[0] if isinstance(d, list) and d else None
        fs = (m or {}).get("feeSchedule") or {}
        if not fs.get("rate") or fs.get("exponent") != 1:
            continue
        p, s = f["price"], f["size"]
        pred = fs["rate"] * (p * (1 - p)) * s
        if pred > 0:
            tested += 1
            if abs(pred - f["fee"]) / max(pred, 1e-9) > 0.01:
                errs += 1
        if tested >= 5:
            break
    if not tested:
        return False, "no exponent=1 fee-bearing fill found to test"
    return errs == 0, f"{tested} taker fills match rate*p*(1-p)*size, {errs} mismatches"


def c_api_is_taker_only():
    """Sample API rows and confirm they classify as taker on chain."""
    head = rpc.block_number()
    d = http.get_json(f"{config.DATA_API}/trades", {"limit": 12}, rate_key="v", per_sec=4)
    EX = {a.lower() for a in config.V1_EXCHANGES + config.V2_EXCHANGES}
    TOP = {config.TOPIC_ORDER_FILLED_V1, config.TOPIC_ORDER_FILLED_V2}
    mk = tk = 0
    for a in d:
        rc = rpc.get_receipt(a["transactionHash"])
        if not rc:
            continue
        for lg in rc["logs"]:
            if lg["address"].lower() not in EX or lg["topics"][0] not in TOP:
                continue
            f = decode.decode(lg)
            if f and f["wallet"] == a["proxyWallet"].lower() and f["token_id"] == str(a["asset"]):
                mk += f["is_maker"]
                tk += 1 - f["is_maker"]
    ok = mk == 0 and tk > 0
    return ok, (f"{tk} taker, {mk} maker -- API still taker-only" if ok
                else f"{tk} taker, {mk} maker -- API MAY NOW INCLUDE MAKER FILLS, panel scope can widen")


def c_resolution_fields():
    d = http.get_json(f"{config.GAMMA_API}/markets/keyset",
                      {"limit": 50, "closed": "true",
                       "end_date_min": config.WINDOW_START_ISO[:10],
                       "end_date_max": config.WINDOW_END_ISO[:10]}, rate_key="v", per_sec=4)
    ms = d.get("markets", [])
    have = sum(1 for m in ms if m.get("closedTime") and m.get("outcomePrices"))
    return have >= 0.95 * len(ms), f"{have}/{len(ms)} closed markets carry closedTime + outcomePrices"


def c_prices_history_resolution():
    d = http.get_json(f"{config.DATA_API}/trades", {"limit": 1}, rate_key="v", per_sec=4)
    tok = d[0]["asset"]
    h = http.get_json(f"{config.CLOB_API}/prices-history",
                      {"market": tok, "interval": "1h", "fidelity": 1}, rate_key="v", per_sec=4)
    pts = h.get("history", [])
    if len(pts) < 5:
        return True, "too few points to measure (market may be new)"
    gaps = sorted(b["t"] - a["t"] for a, b in zip(pts, pts[1:]))
    med = gaps[len(gaps) // 2]
    return med >= 30, (f"median gap {med}s -- still too coarse for the +5s lag" if med >= 30
                       else f"median gap {med}s -- SUB-MINUTE DATA NOW AVAILABLE, revisit edge decay")


def main():
    print("Step 0 verification against live APIs\n")
    checks = [
        ("data API trade shape", c_trades_shape),
        ("data API has no maker/taker/fee", c_trades_no_maker_field),
        ("data API offset ceiling", c_offset_cap),
        ("data API time filters ignored", c_time_filter_still_ignored),
        ("data API is TAKER-ONLY", c_api_is_taker_only),
        ("event topic hashes", c_topics_match),
        ("archive depth at window start", c_archive_depth),
        ("RPC not silently truncating", c_truncation_guard),
        ("maker/taker sentinel", c_maker_taker_sentinel),
        ("fee = rate*p*(1-p)*size", c_fee_formula),
        ("resolution fields present", c_resolution_fields),
        ("prices-history resolution", c_prices_history_resolution),
    ]
    for name, fn in checks:
        check(name, fn)
    failed = [n for n, ok, _ in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
    if failed:
        print("FAILED: " + ", ".join(failed))
        print("\nA failure here does not always mean something is broken -- several of these\n"
              "checks assert a LIMITATION, and Polymarket lifting it would show up as a\n"
              "failure. Read the detail line before changing anything.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
