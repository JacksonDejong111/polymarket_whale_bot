"""Step 4. How long does a candidate's edge survive after they fill?

Only meaningful for wallets that cleared the gate. If the gate is null this
script should not be run at all -- measuring decay on wallets with no
demonstrated edge is measuring noise.

Resolution honesty: there is no order-book snapshot history, so "the price at
+5s" only exists if the market actually traded around then. Observed inter-trade
gaps run from ~14s on the busiest markets to over 2,000s on ordinary ones. Every
lag therefore records both the price and the gap to the nearest real trade, and
is marked unobservable when no trade lands close enough. Unobservable lags are
reported as coverage, never interpolated into a number.
"""

import bisect
import concurrent.futures as cf
import sys

import config
from pmlib import db, http, log

LOGGER = log.get("decay")
JOB = "decay"

MAX_FILLS_PER_WALLET = 120
STREAM_WORKERS = 8


def tolerance(lag):
    """A price counts as 'the price at +lag' only if a real trade lands within
    half the lag of the target time.

    No floor. An earlier version floored this at 15s, which made +5s and +30s
    share a tolerance window and -- worse -- let the +5s lookup match the
    candidate's OWN fill, since that fill sits in the same market stream 5
    seconds from the target. That reported +5s as 98.6% observable while +30s was
    51%, which is impossible, and would have shown zero decay at +5s by
    construction. Forward lookups now also require a trade strictly after the
    fill, so a wallet can never be its own counterfactual.
    """
    return lag * 0.5


def market_stream(cache, condition_id):
    if condition_id in cache:
        return cache[condition_id]
    rows = []
    try:
        for off in (0, 1000):
            d = http.get_json(
                f"{config.DATA_API}/trades",
                {"market": condition_id, "limit": config.DATA_API_PAGE_LIMIT, "offset": off},
                rate_key="dataapi", per_sec=config.DATA_API_RATE_LIMIT_PER_SEC,
            )
            if not isinstance(d, list) or not d:
                break
            rows.extend(d)
            if len(d) < config.DATA_API_PAGE_LIMIT:
                break
    except Exception as e:
        LOGGER.warning("stream failed for %s: %s", condition_id, e)
    pts = sorted((r["timestamp"], float(r["price"]), str(r["asset"])) for r in rows if r.get("price"))
    cache[condition_id] = pts
    return pts


def price_at(pts_ts, pts, target, tol, after_ts):
    """Nearest trade to `target` that happened strictly after `after_ts`.

    `after_ts` is the candidate's own fill time. Without it the candidate's fill
    is itself a candidate observation and short lags measure nothing.
    """
    if not pts:
        return None, None
    i = bisect.bisect_left(pts_ts, target)
    best, bestgap = None, None
    for j in range(max(0, i - 1), min(len(pts), i + 2)):
        if pts_ts[j] <= after_ts:
            continue
        gap = abs(pts_ts[j] - target)
        if bestgap is None or gap < bestgap:
            best, bestgap = pts[j][1], gap
    if bestgap is None or bestgap > tol:
        return None, bestgap
    return best, bestgap


def candidates(con):
    return [r["key"] for r in con.execute(
        "SELECT key FROM collection_state WHERE job='candidates' AND status='done'")]


def main(wallets=None):
    con = db.init()
    db.log_event(con, JOB, "start")
    if wallets is None:
        wallets = candidates(con)
    if not wallets:
        LOGGER.error("no candidate wallets. Step 4 runs only on gate survivors.")
        return 1

    cache = {}
    done = db.done_keys(con, JOB)
    if not done:
        # Only wipe on a fresh run. Clearing unconditionally would discard every
        # wallet already measured each time this resumes after an interruption.
        con.execute("DELETE FROM edge_decay")
        con.commit()

    for wi, w in enumerate(wallets):
        if w in done:
            continue
        fills = con.execute(
            """SELECT token_id, condition_id, side, price, ts, tx_hash, log_index
               FROM fills WHERE wallet=? ORDER BY ts DESC LIMIT ?""",
            (w, MAX_FILLS_PER_WALLET),
        ).fetchall()
        # Prefetch this wallet's market streams in parallel. Each stream is an
        # independent HTTP call and the loop below is otherwise latency-bound.
        need = [c for c in {f["condition_id"] for f in fills} if c not in cache]
        if need:
            with cf.ThreadPoolExecutor(max_workers=STREAM_WORKERS) as ex:
                for cid, pts in zip(need, ex.map(lambda c: market_stream({}, c), need)):
                    cache[cid] = pts

        for f in fills:
            pts = market_stream(cache, f["condition_id"])
            same = [p for p in pts if p[2] == f["token_id"]]
            ts_idx = [p[0] for p in same]
            for lag in config.DECAY_LAGS_SEC:
                px, gap = price_at(ts_idx, same, f["ts"] + lag, tolerance(lag), f["ts"])
                con.execute(
                    """INSERT OR REPLACE INTO edge_decay
                       (wallet,token_id,tx_hash,log_index,fill_ts,fill_price,side,
                        lag_s,px_at_lag,gap_s,observable)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                    (w, f["token_id"], f["tx_hash"], f["log_index"], f["ts"], f["price"],
                     f["side"], lag, px, gap, 1 if px is not None else 0),
                )
        db.mark_done(con, JOB, w, "done", f"{len(fills)} fills")
        con.commit()
        LOGGER.info("wallet %d/%d %s: %d fills", wi + 1, len(wallets), w, len(fills))

    LOGGER.info("--- edge decay coverage by lag ---")
    for r in con.execute(
        """SELECT lag_s, COUNT(*) n, SUM(observable) obs FROM edge_decay GROUP BY lag_s ORDER BY lag_s"""
    ):
        pct = 100.0 * (r["obs"] or 0) / max(r["n"], 1)
        LOGGER.info("  +%-5ds observable %d/%d (%.1f%%)", r["lag_s"], r["obs"] or 0, r["n"], pct)
    db.log_event(con, JOB, "done")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
