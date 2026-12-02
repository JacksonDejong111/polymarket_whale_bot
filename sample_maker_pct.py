"""DISABLED. This estimator returns 0.000 for every wallet and I do not know why.

Do not run it, and do not "fix" it without reading this.

WHAT HAPPENED. Run 2026-09-12 against 1,538 wallets: every one came back at
exactly 0.000 maker share, on healthy samples of 32-40 receipts each. A uniform
zero across that many wallets is an artefact, not a measurement. The 1,992
values it wrote have been cleared.

WHAT IS ESTABLISHED.
  - decode.decode() is correct. Tested on a live receipt it returns is_maker=1
    for a resting maker row and 0 for the taker aggregate row, as documented.
  - All 74,017 chain-sourced fills in the database carry is_maker=0. Not one is
    1. Any maker share derived from `fills` is therefore uniformly zero however
    it is sampled.
  - backfill_onchain.py queries BOTH roles (topics[2]=wallet and
    topics[3]=wallet), so maker rows should be present. They are not. That
    contradiction is UNRESOLVED.
  - Restricting the sample to chain-sourced transactions changes nothing, which
    rules out the obvious explanation that API rows are taker-only.

USE INSTEAD: wallet_metrics.maker_pct, written by compute_metrics.py from
`discovery_samples` -- maker/fill counts gathered during block-range discovery,
which sees both sides of every match in the window and is unbiased. It has the
distribution you would expect:

    exactly 0   1,153      35-70%   221
    0-35%         196      >70%     411

That is the column the market-maker filter reads, and it is sound. Its error
rates against the is_market_maker heuristic are 12% false positive and 31% false
negative across the 1,981 wallets it covers.

WHY THIS IS NOT WORTH FIXING YET. The walk-forward cannot score the
market-maker filter at all: removing it entirely moves the result from 10.66% to
10.95%. The test measures the wallets' own returns and never charges a follower
for the spread a maker earns, so the filter's value is invisible to it. See
sweep_mm_filter.py. Sharpening an input to a filter no available metric can
score buys nothing measurable.
"""

import sys as _sys

print(__doc__)
print("Refusing to run -- see the module docstring.")
_sys.exit(1)


import concurrent.futures as cf
import math
import random
import sys

import config
from pmlib import db, decode, log, rpc

LOGGER = log.get("maker_pct")
JOB = "maker_pct"
RECEIPT_WORKERS = 8

ALL_TOPICS = {config.TOPIC_ORDER_FILLED_V1, config.TOPIC_ORDER_FILLED_V2}
EXCHANGES = {a.lower() for a in config.V1_EXCHANGES + config.V2_EXCHANGES}


def wilson(k, n, z=1.96):
    if n == 0:
        return None, None
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    m = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (c - m) / d, (c + m) / d


def needs_sampling(con):
    """Only wallets that could actually reach the gate, and that the block sample
    did not already measure.

    Sampling every panel wallet would be ~120,000 receipt fetches. Restricting to
    wallets with enough resolved positions in BOTH periods -- the only ones the
    gate can score -- cuts that by an order of magnitude and costs nothing, since
    a maker share for a wallet that cannot be scored is never read.

    Falls back to fill counts when positions have not been built yet.
    """
    have = {
        r["wallet"]
        for r in con.execute(
            "SELECT wallet FROM discovery_samples WHERE fills_seen >= ?",
            (config.MAKER_PCT_MIN_SAMPLE,))
    }
    has_pos = con.execute(
        "SELECT COUNT(*) c FROM positions").fetchone()["c"] > 0
    if has_pos:
        rows = con.execute(
            """SELECT wallet FROM (
                 SELECT wallet,
                        SUM(CASE WHEN period='A' AND resolved=1 THEN 1 ELSE 0 END) a,
                        SUM(CASE WHEN period='B' AND resolved=1 THEN 1 ELSE 0 END) b
                 FROM positions GROUP BY wallet)
               WHERE a >= ? AND b >= ?""",
            (config.MIN_RESOLVED_POSITIONS, config.MIN_RESOLVED_POSITIONS)).fetchall()
        LOGGER.info("targeting gate-eligible wallets from positions table")
    else:
        rows = con.execute(
            "SELECT wallet, COUNT(*) n FROM fills GROUP BY wallet HAVING n >= ?",
            (config.MAKER_PCT_MIN_SAMPLE,)).fetchall()
        LOGGER.info("positions not built yet; falling back to fill counts")
    return [r["wallet"] for r in rows if r["wallet"] not in have]


def main():
    con = db.init()
    db.log_event(con, JOB, "start")
    todo = needs_sampling(con)
    done = db.done_keys(con, JOB)
    todo = [w for w in todo if w not in done]
    LOGGER.info("%d wallets need a sampled maker share (%d already done)", len(todo), len(done))

    rng = random.Random(23)
    skipped = 0
    for i, w in enumerate(todo):
        # Only chain-sourced transactions carry both sides of a match. Sampling
        # API-sourced ones measures nothing: the API lists the wallet's taker
        # fills, so the sample is 100% taker before a single receipt is read.
        chain_n = con.execute(
            "SELECT COUNT(*) c FROM fills WHERE wallet=? AND source='chain'",
            (w,)).fetchone()["c"]
        if not chain_n:
            skipped += 1
            db.mark_done(con, JOB, w, "skipped", "no chain-sourced fills to sample")
            con.commit()
            continue
        txs = [
            r["tx_hash"]
            for r in con.execute(
                "SELECT DISTINCT tx_hash FROM fills "
                "WHERE wallet=? AND tx_hash!='' AND source='chain'", (w,))
        ]
        if len(txs) > config.MAKER_PCT_SAMPLE_TXS:
            txs = rng.sample(txs, config.MAKER_PCT_SAMPLE_TXS)
        mk = n = 0

        def fetch(tx):
            try:
                return tx, rpc.get_receipt(tx)
            except Exception as e:
                LOGGER.debug("receipt %s failed: %s", tx[:14], e)
                return tx, None

        with cf.ThreadPoolExecutor(max_workers=RECEIPT_WORKERS) as ex:
            receipts = list(ex.map(fetch, txs))

        for tx, rc in receipts:
            if not rc:
                continue
            for lg in rc.get("logs", []):
                if lg["address"].lower() not in EXCHANGES:
                    continue
                if lg["topics"][0] not in ALL_TOPICS:
                    continue
                f = decode.decode(lg)
                if not f or f["wallet"] != w:
                    continue
                n += 1
                mk += f["is_maker"]
                con.execute(
                    """UPDATE fills SET is_maker=?, fee=?, source='chain', block=?
                       WHERE wallet=? AND tx_hash=? AND is_maker IS NULL""",
                    (f["is_maker"], f["fee"], f["block"], w, tx),
                )
        if n >= config.MAKER_PCT_MIN_SAMPLE:
            lo, hi = wilson(mk, n)
            pct = mk / n
        else:
            lo = hi = pct = None
        con.execute(
            """INSERT INTO wallets(wallet,maker_pct,maker_pct_n,maker_pct_lo,maker_pct_hi)
               VALUES (?,?,?,?,?)
               ON CONFLICT(wallet) DO UPDATE SET maker_pct=excluded.maker_pct,
                 maker_pct_n=excluded.maker_pct_n, maker_pct_lo=excluded.maker_pct_lo,
                 maker_pct_hi=excluded.maker_pct_hi""",
            (w, pct, n, lo, hi),
        )
        db.mark_done(con, JOB, w, "done", f"{mk}/{n}")
        con.commit()
        if (i + 1) % 25 == 0:
            LOGGER.info("%d/%d wallets sampled", i + 1, len(todo))

    if skipped:
        LOGGER.warning("skipped %d wallet(s) with no chain-sourced fills -- their "
                       "maker share cannot be sampled this way, see the module "
                       "docstring", skipped)
    r = con.execute(
        "SELECT COUNT(*) n, AVG(maker_pct) a FROM wallets WHERE maker_pct IS NOT NULL"
    ).fetchone()
    LOGGER.info("maker share estimated for %d wallets, mean %.3f", r["n"], r["a"] or 0)
    db.log_event(con, JOB, "done")
    con.close()


if __name__ == "__main__":
    sys.exit(main())

