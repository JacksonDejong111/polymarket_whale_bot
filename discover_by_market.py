"""Second discovery source: sample MARKETS, then take everyone who traded them.

Block sampling (discover_wallets.py) is activity-weighted -- the chance a wallet
appears is proportional to how many fills it made -- so on its own it builds a
panel of high-frequency traders and quietly omits the patient, few-positions-a-
year bettor. That is the wrong bias for this question, since a low-turnover
trader with real edge is the most copyable kind there is.

Sampling markets instead weights by market, not by wallet activity: a wallet
that took one position in a sampled market is as visible as one that made two
hundred. Markets are stratified across the window and across volume deciles so
the sample is not dominated by the 5-minute crypto families that make up most of
the market count.

The two sources together are the panel. Neither is the leaderboard.
"""

import concurrent.futures as cf
import random
import sys
import time

import config
from pmlib import db, http, log

LOGGER = log.get("discover_mkt")
JOB = "discover_mkt"

FETCH_WORKERS = 8
N_MARKETS = 2500
VOLUME_FLOOR = 5000.0


def sample_markets(con, seed=11):
    """Stratify by resolution month and volume tercile so the sample is not all
    5-minute crypto markets, which dominate raw market count."""
    rows = con.execute(
        """SELECT condition_id, resolution_ts, volume, category FROM markets
           WHERE resolution_ts IS NOT NULL AND resolution_clean=1
             AND resolution_ts >= ? AND resolution_ts < ? AND volume >= ?""",
        (config.WINDOW_START_TS, config.WINDOW_END_TS, VOLUME_FLOOR),
    ).fetchall()
    if not rows:
        return []
    strata = {}
    for r in rows:
        month = time.strftime("%Y-%m", time.gmtime(r["resolution_ts"]))
        strata.setdefault((month, r["category"]), []).append(r["condition_id"])
    rng = random.Random(seed)
    per = max(1, N_MARKETS // max(len(strata), 1))
    out = []
    for key, ids in sorted(strata.items()):
        rng.shuffle(ids)
        out.extend(ids[:per])
    rng.shuffle(out)
    LOGGER.info("sampled %d markets from %d strata (of %d eligible markets)",
                len(out), len(strata), len(rows))
    return out[:N_MARKETS]


def market_traders(condition_id):
    agg = {}
    for off in (0, 1000, 2000, 3000):
        d = http.get_json(
            f"{config.DATA_API}/trades",
            {"market": condition_id, "limit": config.DATA_API_PAGE_LIMIT, "offset": off},
            rate_key="dataapi", per_sec=config.DATA_API_RATE_LIMIT_PER_SEC,
        )
        if not isinstance(d, list) or not d:
            break
        for r in d:
            w = (r.get("proxyWallet") or "").lower()
            if not w:
                continue
            a = agg.setdefault(w, [0, 0.0])
            a[0] += 1
            a[1] += float(r.get("size") or 0) * float(r.get("price") or 0)
        if len(d) < config.DATA_API_PAGE_LIMIT:
            break
    return agg


def main():
    con = db.init()
    db.log_event(con, JOB, "start")
    con.execute("""CREATE TABLE IF NOT EXISTS market_discovery (
        wallet TEXT PRIMARY KEY, markets_seen INTEGER DEFAULT 0,
        fills_seen INTEGER DEFAULT 0, notional REAL DEFAULT 0)""")
    con.commit()

    mkts = sample_markets(con)
    done = db.done_keys(con, JOB)
    todo = [m for m in mkts if m not in done]
    LOGGER.info("%d markets to scan (%d already done)", len(todo), len(done))

    # Fetching is latency-bound. Fetch in parallel, write on this thread only:
    # the aggregates use += on conflict, so two writers would double-count.
    t0 = time.time()

    def job(cid):
        try:
            return cid, market_traders(cid), None
        except Exception as e:
            return cid, None, e

    with cf.ThreadPoolExecutor(max_workers=FETCH_WORKERS) as ex:
        for i, (cid, agg, err) in enumerate(ex.map(job, todo)):
            if err is not None:
                LOGGER.warning("market %s failed: %s", cid[:14], err)
                db.mark_done(con, JOB, cid, "error", str(err)[:150])
                con.commit()
                continue
            for w, (n, notional) in agg.items():
                con.execute(
                    """INSERT INTO market_discovery(wallet,markets_seen,fills_seen,notional)
                       VALUES (?,1,?,?)
                       ON CONFLICT(wallet) DO UPDATE SET
                         markets_seen=markets_seen+1,
                         fills_seen=fills_seen+excluded.fills_seen,
                         notional=notional+excluded.notional""",
                    (w, n, notional),
                )
            db.mark_done(con, JOB, cid, "done", f"{len(agg)} traders")
            con.commit()
            if (i + 1) % 200 == 0:
                tot = con.execute("SELECT COUNT(*) c FROM market_discovery").fetchone()["c"]
                el = time.time() - t0
                LOGGER.info("market %d/%d wallets=%d (%.0fs, eta %.0fmin)",
                            i + 1, len(todo), tot, el, (len(todo) - i - 1) / max((i + 1) / el, 1e-9) / 60)

    r = con.execute(
        """SELECT COUNT(*) n,
                  SUM(CASE WHEN markets_seen>=3 THEN 1 ELSE 0 END) m3,
                  SUM(CASE WHEN markets_seen>=5 THEN 1 ELSE 0 END) m5
           FROM market_discovery""").fetchone()
    LOGGER.info("market-discovered wallets=%d  >=3 markets: %d  >=5 markets: %d",
                r["n"], r["m3"] or 0, r["m5"] or 0)
    db.log_event(con, JOB, "done", f"{r['n']} wallets")
    con.close()


if __name__ == "__main__":
    sys.exit(main())
