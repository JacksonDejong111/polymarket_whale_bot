"""Pull per-wallet fill history from the data API for every panel wallet.

The data API caps at offset 10,000 with no working time filter, so for a
high-frequency wallet this cannot reach the start of the window. Those wallets
are flagged api_capped=1 rather than being silently treated as complete; they
are backfilled on chain by backfill_onchain.py and any that are not backfilled
are reported as a coverage gap.
"""

import concurrent.futures as cf
import random
import sys
import time
from collections import defaultdict

import config
from pmlib import db, http, log

LOGGER = log.get("collect_fills")
JOB = "fills_api"
FETCH_WORKERS = 8


def panel_wallets(con):
    """Union of both discovery sources, RANDOMLY sampled within each.

    Taking the top wallets by activity would be actively harmful: the block
    sample covers 0.14% of blocks, so the most-seen wallets are exactly the ones
    whose true fill count exceeds the data API's 10,000-row ceiling. Ranking by
    activity would therefore build a panel where every member has a truncated
    period A -- the opposite of what the gate needs. Random sampling within each
    pool keeps the pool's own (documented) selection properties without
    concentrating on the uncollectable extreme.
    """
    rng = random.Random(1729)
    block = [
        r["wallet"]
        for r in con.execute(
            "SELECT wallet FROM discovery_samples WHERE fills_seen >= ? AND fills_seen < ?",
            (config.MIN_FILLS_FOR_PANEL, config.CAPPED_FILLS_SEEN))
    ]
    rng.shuffle(block)
    has_mkt = con.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='market_discovery'"
    ).fetchone()
    mkt = []
    if has_mkt:
        mkt = [
            r["wallet"]
            for r in con.execute(
                "SELECT wallet FROM market_discovery WHERE markets_seen >= ?",
                (config.MIN_MARKETS_FOR_PANEL,))
        ]
        rng.shuffle(mkt)
    block = [(w, 0) for w in block]
    mkt = [(w, 0) for w in mkt]
    LOGGER.info("discovery sources (collectible band): block=%d wallets, market=%d wallets",
                len(block), len(mkt))

    half = config.PANEL_MAX_WALLETS // 2
    picked, seen = [], set()
    for src, name in ((block[:half], "block"), (mkt[:half], "market")):
        for w, score in src:
            if w not in seen:
                seen.add(w)
                picked.append((w, score, name))
    # fill any remaining budget from whichever source still has candidates
    for src, name in ((block[half:], "block"), (mkt[half:], "market")):
        for w, score in src:
            if len(picked) >= config.PANEL_MAX_WALLETS:
                break
            if w not in seen:
                seen.add(w)
                picked.append((w, score, name))
    LOGGER.info("panel: %d wallets (cap %d), overlap between sources=%d",
                len(picked), config.PANEL_MAX_WALLETS,
                len({w for w, _ in block} & {w for w, _ in mkt}))
    return picked


def fetch_wallet(wallet):
    """Return (rows, capped). Rows are trimmed to the study window."""
    out = []
    capped = False
    offset = 0
    reached_start = False
    while offset <= config.DATA_API_MAX_OFFSET:
        d = http.get_json(
            f"{config.DATA_API}/trades",
            {"user": wallet, "limit": config.DATA_API_PAGE_LIMIT, "offset": offset},
            rate_key="dataapi", per_sec=config.DATA_API_RATE_LIMIT_PER_SEC,
        )
        if not isinstance(d, list) or not d:
            reached_start = True
            break
        out.extend(d)
        if min(r["timestamp"] for r in d) < config.WINDOW_START_TS:
            reached_start = True
            break
        if len(d) < config.DATA_API_PAGE_LIMIT:
            reached_start = True
            break
        offset += config.DATA_API_PAGE_LIMIT

    if not reached_start:
        capped = True
    return out, capped


def store(con, wallet, rows):
    # Deterministic synthetic log index: position within the wallet's rows for
    # that transaction, in returned order. The data API exposes no log index and
    # a wallet can have several fills in one transaction.
    seen = defaultdict(int)
    n = 0
    for r in rows:
        ts = r.get("timestamp")
        if ts is None or not (config.WINDOW_START_TS <= ts < config.WINDOW_END_TS):
            continue
        tx = r.get("transactionHash") or ""
        idx = seen[tx]
        seen[tx] += 1
        con.execute(
            """INSERT OR IGNORE INTO fills
               (wallet,token_id,condition_id,side,size,price,ts,tx_hash,log_index,
                block,is_maker,fee,exchange_version,source)
               VALUES (?,?,?,?,?,?,?,?,?,NULL,NULL,NULL,?,'api')""",
            (
                wallet, str(r.get("asset")), r.get("conditionId"), r.get("side"),
                float(r.get("size") or 0), float(r.get("price") or 0), ts, tx, idx,
                "v1" if ts < config.AB_SPLIT_TS else "v2",
            ),
        )
        n += 1
    return n


def main():
    con = db.init()
    db.log_event(con, JOB, "start")
    wallets = panel_wallets(con)
    done = db.done_keys(con, JOB)
    todo = [w for w in wallets if w[0] not in done]
    LOGGER.info("panel=%d wallets, %d already collected, %d to go", len(wallets), len(done), len(todo))

    # Fetching is latency-bound: a wallet needing 10 pages spends most of its
    # time waiting on the wire, not on the shared rate limiter. Fetch in
    # parallel, write on this thread only -- sqlite writes are serialised anyway
    # and the store step is ~1% of the cost.
    t0 = time.time()
    capped_n = 0

    def job(item):
        w, _score, src = item
        try:
            rows, capped = fetch_wallet(w)
            return w, src, rows, capped, None
        except Exception as e:
            return w, src, None, False, e

    with cf.ThreadPoolExecutor(max_workers=FETCH_WORKERS) as ex:
        for i, (w, src, rows, capped, err) in enumerate(ex.map(job, todo)):
            if err is not None:
                LOGGER.error("wallet %s failed: %s", w, err)
                db.mark_done(con, JOB, w, "error", str(err)[:200])
                con.commit()
                continue
            n = store(con, w, rows)
            capped_n += int(capped)
            con.execute(
                """INSERT INTO wallets(wallet,discovery_src,n_fills_api,api_capped)
                   VALUES (?,?,?,?)
                   ON CONFLICT(wallet) DO UPDATE SET n_fills_api=excluded.n_fills_api,
                                                     api_capped=excluded.api_capped,
                                                     discovery_src=excluded.discovery_src""",
                (w, src, n, int(capped)),
            )
            con.execute(
                """UPDATE wallets SET first_seen_ts=(SELECT MIN(ts) FROM fills WHERE wallet=?),
                                      last_seen_ts=(SELECT MAX(ts) FROM fills WHERE wallet=?)
                   WHERE wallet=?""", (w, w, w))
            db.mark_done(con, JOB, w, "done", f"{n} fills capped={int(capped)}")
            con.commit()
            if (i + 1) % 50 == 0:
                el = time.time() - t0
                rate = (i + 1) / max(el, 1)
                LOGGER.info("%d/%d wallets (%.2f/s, capped so far %d, eta %.0fmin)",
                            i + 1, len(todo), rate, capped_n, (len(todo) - i - 1) / max(rate, 1e-9) / 60)

    r = con.execute(
        """SELECT COUNT(DISTINCT wallet) w, COUNT(*) f,
                  SUM(api_capped) FROM wallets""").fetchone()
    tot = con.execute("SELECT COUNT(*) c FROM fills WHERE source='api'").fetchone()["c"]
    cap = con.execute("SELECT COUNT(*) c FROM wallets WHERE api_capped=1").fetchone()["c"]
    LOGGER.info("stored %d api fills across %d wallets, %d capped", tot, r["w"], cap)
    db.log_event(con, JOB, "done", f"{tot} fills {cap} capped")
    con.close()


if __name__ == "__main__":
    sys.exit(main())
