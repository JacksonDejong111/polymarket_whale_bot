"""Backfill period A history on chain for wallets truncated by the data API.

The data API returns at most the 10,000 most recent fills per wallet and has no
working time filter, so a high-frequency wallet's period A history is simply
absent. Those wallets do not merely look smaller than they are -- they usually
fall out of the gate entirely, because the gate needs resolved positions in both
periods. Left alone that silently restricts the study to low-frequency traders.

Cost is per block range, not per result, so a selective topic filter still walks
the window in 10,000-block steps:

    V1 era  9.92M blocks -> 992 chunks x 2 contracts x 2 roles = 3,968 requests
    V2 era  7.31M blocks -> 731 chunks x 1 contract  x 2 roles = 1,462 requests

At ~8 req/s across both archive endpoints that is roughly 11 minutes per wallet.
Only the V1 era is backfilled by default: the API's 10,000 recent fills already
cover period B for all but the very heaviest wallets, so spending the budget
there would buy little.

Resumable at (wallet, contract, role, chunk) granularity.
"""

import sys
import time

import config
from pmlib import db, decode, log, rpc

LOGGER = log.get("backfill")
JOB = "backfill"


def targets(con, n):
    rows = con.execute(
        """SELECT w.wallet, w.n_fills_api, COALESCE(d.fills_seen,0) act
           FROM wallets w LEFT JOIN discovery_samples d ON d.wallet=w.wallet
           WHERE w.api_capped=1 AND w.onchain_backfilled=0
           ORDER BY act DESC, w.n_fills_api DESC LIMIT ?""", (n,)).fetchall()
    return [r["wallet"] for r in rows]


def eras(period_a_only=True):
    out = [("v1", config.V1_EXCHANGES, config.TOPIC_ORDER_FILLED_V1,
            config.BLOCK_WINDOW_START, config.BLOCK_V2_CUTOVER - 1)]
    if not period_a_only:
        out.append(("v2", config.V2_EXCHANGES, config.TOPIC_ORDER_FILLED_V2,
                    config.BLOCK_V2_CUTOVER, config.BLOCK_WINDOW_END))
    return out


def store(con, wallet, fills, token_cond):
    n = 0
    for f in fills:
        ts = rpc.block_to_ts_approx(f["block"])
        cond = token_cond.get(f["token_id"])
        con.execute(
            """INSERT OR REPLACE INTO fills
               (wallet,token_id,condition_id,side,size,price,ts,tx_hash,log_index,
                block,is_maker,fee,exchange_version,source)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?, 'chain')""",
            (wallet, f["token_id"], cond, f["side"], f["size"], f["price"], ts,
             f["tx_hash"], f["log_index"], f["block"], f["is_maker"], f["fee"],
             f["exchange_version"]),
        )
        n += 1
    return n


def main(limit=None):
    con = db.init()
    db.log_event(con, JOB, "start")
    limit = limit or config.BACKFILL_TOP_N_CAPPED
    ws = targets(con, limit)
    if not ws:
        LOGGER.info("no capped wallets awaiting backfill")
        return 0
    token_cond = {r["token_id"]: r["condition_id"] for r in con.execute("SELECT * FROM tokens")}
    LOGGER.info("backfilling %d capped wallets (period A only)", len(ws))

    for wi, w in enumerate(ws):
        t0 = time.time()
        total = 0
        for era, addrs, topic, lo, hi in eras(period_a_only=True):
            for addr in addrs:
                for role in ("maker", "taker"):
                    key = f"{w}|{addr}|{role}|{era}"
                    if db.is_done(con, JOB, key):
                        continue
                    try:
                        logs = rpc.get_logs_for_wallet(w, topic, addr, lo, hi, role)
                    except Exception as e:
                        LOGGER.error("%s %s %s failed: %s", w[:12], addr[:10], role, e)
                        db.mark_done(con, JOB, key, "error", str(e)[:180])
                        con.commit()
                        continue
                    fills = [f for f in (decode.decode(l) for l in logs) if f]
                    total += store(con, w, fills, token_cond)
                    db.mark_done(con, JOB, key, "done", f"{len(fills)} fills")
                    con.commit()
        # De-duplicate against the API rows. API fills carry a synthetic
        # log_index (position within the transaction) while chain fills carry the
        # real one, so the same fill can land twice under different primary keys
        # and be counted twice. Chain rows are strictly better -- they have exact
        # maker/taker and fees -- so drop the API rows this backfill supersedes.
        lo_ts = rpc.block_to_ts_approx(config.BLOCK_WINDOW_START)
        hi_ts = rpc.block_to_ts_approx(config.BLOCK_V2_CUTOVER)
        dropped = con.execute(
            "DELETE FROM fills WHERE wallet=? AND source='api' AND ts>=? AND ts<?",
            (w, lo_ts, hi_ts)).rowcount
        con.execute("UPDATE wallets SET onchain_backfilled=1 WHERE wallet=?", (w,))
        con.commit()
        if dropped:
            LOGGER.info("  superseded %d api rows for %s in the backfilled range", dropped, w)
        LOGGER.info("wallet %d/%d %s: +%d chain fills (%.1f min)",
                    wi + 1, len(ws), w, total, (time.time() - t0) / 60)

    n = con.execute("SELECT COUNT(*) c FROM wallets WHERE onchain_backfilled=1").fetchone()["c"]
    cap = con.execute("SELECT COUNT(*) c FROM wallets WHERE api_capped=1").fetchone()["c"]
    LOGGER.info("backfilled %d of %d capped wallets", n, cap)
    db.log_event(con, JOB, "done", f"{n}/{cap}")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(int(sys.argv[1]) if len(sys.argv) > 1 else None))
