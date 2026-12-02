"""Build the wallet panel by uniform on-chain block sampling.

Deliberately NOT the leaderboard. Sampling the chain at evenly spaced points
across the window gives an activity-weighted but survivorship-free view of who
traded: wallets that blew up in month 3 and vanished are as visible as wallets
that are still winning today. A leaderboard-derived panel cannot see the former,
which is the bias that makes copy-trading backtests look better than they are.

A full scan is impossible -- roughly 1.05 billion OrderFilled events exist in the
window -- so the panel comes from sampled windows instead.
"""

import sys
import time

import config
from pmlib import db, decode, log, rpc

LOGGER = log.get("discover")
JOB = "discover"


def window_starts():
    lo, hi = config.BLOCK_WINDOW_START, config.BLOCK_WINDOW_END
    n = config.DISCOVERY_WINDOWS
    step = (hi - lo) // n
    return [lo + i * step for i in range(n)]


def contracts_for(block):
    if block < config.BLOCK_V2_CUTOVER:
        return config.V1_EXCHANGES, config.TOPIC_ORDER_FILLED_V1, "v1"
    return config.V2_EXCHANGES, config.TOPIC_ORDER_FILLED_V2, "v2"


def main():
    con = db.init()
    db.log_event(con, JOB, "start")
    done = db.done_keys(con, JOB)
    starts = window_starts()
    LOGGER.info("%d windows of %d blocks, %d already done",
                len(starts), config.DISCOVERY_WINDOW_BLOCKS, len(done))

    t0 = time.time()
    for i, start in enumerate(starts):
        if str(start) in done:
            continue
        end = start + config.DISCOVERY_WINDOW_BLOCKS - 1
        addrs, topic, era = contracts_for(start)
        agg = {}
        nlogs = 0
        for addr in addrs:
            for lg in rpc.get_logs(addr, [topic], start, end):
                f = decode.decode(lg)
                if not f:
                    continue
                nlogs += 1
                a = agg.setdefault(f["wallet"], [0, 0, None, None, 0.0])
                a[0] += 1
                a[1] += f["is_maker"]
                a[2] = f["block"] if a[2] is None else min(a[2], f["block"])
                a[3] = f["block"] if a[3] is None else max(a[3], f["block"])
                a[4] += f["usdc"]

        for w, (n, mk, b0, b1, notional) in agg.items():
            con.execute(
                """INSERT INTO discovery_samples
                   (wallet,fills_seen,maker_seen,windows_seen,first_block,last_block,
                    era_v1_fills,era_v2_fills,notional)
                   VALUES (?,?,?,1,?,?,?,?,?)
                   ON CONFLICT(wallet) DO UPDATE SET
                     fills_seen=fills_seen+excluded.fills_seen,
                     maker_seen=maker_seen+excluded.maker_seen,
                     windows_seen=windows_seen+1,
                     first_block=MIN(first_block,excluded.first_block),
                     last_block=MAX(last_block,excluded.last_block),
                     era_v1_fills=era_v1_fills+excluded.era_v1_fills,
                     era_v2_fills=era_v2_fills+excluded.era_v2_fills,
                     notional=notional+excluded.notional""",
                (w, n, mk, b0, b1, n if era == "v1" else 0, n if era == "v2" else 0, notional),
            )
        db.mark_done(con, JOB, start, "done", f"{nlogs} fills {len(agg)} wallets {era}")
        con.commit()

        if (i + 1) % 20 == 0:
            tot = con.execute("SELECT COUNT(*) c FROM discovery_samples").fetchone()["c"]
            el = time.time() - t0
            LOGGER.info("window %d/%d block=%d era=%s wallets_total=%d (%.0fs)",
                        i + 1, len(starts), start, era, tot, el)

    r = con.execute(
        """SELECT COUNT(*) n, SUM(fills_seen) f, SUM(maker_seen) m,
                  SUM(CASE WHEN fills_seen>=? THEN 1 ELSE 0 END) above
           FROM discovery_samples""", (config.MIN_FILLS_FOR_PANEL,)
    ).fetchone()
    LOGGER.info("discovered wallets=%d fills_sampled=%d maker_share=%.3f above_threshold=%d",
                r["n"], r["f"] or 0, (r["m"] or 0) / max(r["f"] or 1, 1), r["above"] or 0)
    db.log_event(con, JOB, "done", f"{r['n']} wallets")
    con.close()


if __name__ == "__main__":
    sys.exit(main())
