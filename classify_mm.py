"""Flag wallets that behave like market makers rather than directional traders.

A market maker's P&L comes from spread capture and rebates, not from predicting
outcomes. Their fills are not copyable: by the time a copier sees a resting
order get hit, the maker is already quoting the other side. Leaving them in the
panel inflates apparent skill, and they are exactly the wallets a naive
leaderboard-following bot ends up shadowing.

Three independent signatures, recorded separately so the reason is auditable:
  maker_heavy   - overwhelmingly provides rather than takes liquidity
  grinder       - very high trade count at tiny per-trade edge
  two_sided     - repeatedly holds both sides of the same market
"""

import sys

import config
from pmlib import db, log

LOGGER = log.get("classify_mm")
JOB = "classify_mm"


def two_sided_share(con, wallet, period_lo, period_hi, binary_conds):
    """Share of the wallet's BINARY markets where it bought both outcome tokens.

    An earlier version counted a market as two-sided when the wallet had both a
    BUY and a SELL in it. That is just a round trip -- buy, then sell to close --
    which is what every directional trader does, and it flagged 89% of all
    market-maker classifications, about half the panel. Useless as a filter.

    Buying BOTH sides of a binary market is the real signature: it is a position
    with no directional exposure, which is what quoting both sides produces.
    Restricted to binary conditions on purpose -- in a multi-outcome neg-risk
    market (ten candidates for one office) holding two outcomes is ordinary
    directional betting, not market making.
    """
    rows = con.execute(
        """SELECT condition_id, token_id FROM fills
           WHERE wallet=? AND ts>=? AND ts<? AND side='BUY'
           GROUP BY condition_id, token_id""",
        (wallet, period_lo, period_hi),
    ).fetchall()
    by_cond = {}
    for r in rows:
        by_cond.setdefault(r["condition_id"], set()).add(r["token_id"])
    binary = {c: t for c, t in by_cond.items() if c in binary_conds}
    if not binary:
        return 0.0
    both = sum(1 for toks in binary.values() if len(toks) > 1)
    return both / len(binary)


def main():
    con = db.init()
    db.log_event(con, JOB, "start")
    bounds = {
        "A": (config.WINDOW_START_TS, config.AB_SPLIT_TS),
        "B": (config.AB_SPLIT_TS, config.WINDOW_END_TS),
    }
    # Conditions with exactly two outcome tokens. Buying both sides only means
    # "no directional exposure" in a binary market.
    binary_conds = {
        r["condition_id"]
        for r in con.execute(
            "SELECT condition_id FROM tokens GROUP BY condition_id HAVING COUNT(*)=2")
    }
    LOGGER.info("binary conditions: %d", len(binary_conds))

    rows = con.execute("SELECT * FROM wallet_metrics").fetchall()
    flagged = 0
    for r in rows:
        reasons = []
        mp = r["maker_pct"]
        if mp is not None and mp >= config.MM_MAKER_PCT_THRESHOLD:
            reasons.append(f"maker_heavy({mp:.2f})")
        mean_r = r["mean_ret_per_dollar"]
        if (r["n_trades"] >= config.MM_MIN_TRADE_COUNT and mean_r is not None
                and abs(mean_r) <= config.MM_MAX_MEAN_RETURN_PER_TRADE):
            reasons.append(f"grinder(n={r['n_trades']},ret={mean_r:.4f})")
        lo, hi = bounds[r["period"]]
        ts = two_sided_share(con, r["wallet"], lo, hi, binary_conds)
        if ts >= config.MM_TWO_SIDED_SAME_MARKET_PCT:
            reasons.append(f"two_sided({ts:.2f})")

        is_mm = 1 if reasons else 0
        flagged += is_mm
        con.execute(
            "UPDATE wallet_metrics SET is_market_maker=?, mm_reasons=? WHERE wallet=? AND period=?",
            (is_mm, ";".join(reasons), r["wallet"], r["period"]),
        )
    con.commit()
    LOGGER.info("flagged %d of %d wallet-period rows as market-maker-like", flagged, len(rows))
    for r in con.execute(
        """SELECT period, COUNT(*) n, SUM(is_market_maker) mm
           FROM wallet_metrics GROUP BY period"""
    ):
        LOGGER.info("  period %s: %d/%d flagged", r["period"], r["mm"] or 0, r["n"])
    db.log_event(con, JOB, "done", f"{flagged} flagged")
    con.close()


if __name__ == "__main__":
    sys.exit(main())
