"""Step 2 metrics, computed separately for period A and period B.

Periods are unequal (A=232 days, B=133 days) because the split is the V2
cutover, so anything compared across periods is rate-normalised.

Concentration ratios use gross profit (the sum of winning positions) as the
denominator, not net P&L. Net P&L can be near zero or negative, which would make
the ratio explode or flip sign and read as a spurious 3000% concentration.
"""

import json
import math
import statistics
import sys

import config
from pmlib import db, log

LOGGER = log.get("metrics")
JOB = "metrics"


def max_drawdown(pnl_series):
    """Peak-to-trough of the cumulative realised P&L curve, in dollars."""
    peak = 0.0
    cum = 0.0
    worst = 0.0
    for p in pnl_series:
        cum += p
        peak = max(peak, cum)
        worst = min(worst, cum - peak)
    return -worst


def concentration(pnls):
    wins = sorted((p for p in pnls if p > 0), reverse=True)
    gross = sum(wins)
    if gross <= 0:
        return None, None
    top1 = wins[0] / gross
    k = max(1, int(math.ceil(len(pnls) * config.TOP_PCT_BUCKET)))
    top5 = sum(wins[:k]) / gross
    return top1, min(top5, 1.0)


def main():
    con = db.init()
    db.log_event(con, JOB, "start")
    con.execute("DELETE FROM wallet_metrics")
    con.commit()

    cats = {r["condition_id"]: r["category"] for r in con.execute("SELECT condition_id,category FROM markets")}
    maker = {
        r["wallet"]: (r["maker_seen"], r["fills_seen"])
        for r in con.execute("SELECT wallet,maker_seen,fills_seen FROM discovery_samples")
    }
    # Chain-sourced maker share is exact where we have it and overrides the sample.
    chain_maker = {}
    for r in con.execute(
        """SELECT wallet, SUM(is_maker) mk, COUNT(*) n FROM fills
           WHERE source='chain' AND is_maker IS NOT NULL GROUP BY wallet"""
    ):
        chain_maker[r["wallet"]] = (r["mk"], r["n"])

    # Stream grouped by (wallet, period) rather than materialising every position.
    # A few thousand wallets at a few hundred positions each is millions of Row
    # objects, which is gigabytes held for no reason -- the rows are already
    # ordered, so only one wallet-period needs to be in memory at a time.
    rcon = db.connect()
    cur = rcon.execute(
        """SELECT wallet, period, condition_id, net_pnl, gross_pnl, fees_paid,
                  capital_at_risk, return_per_dollar, holding_period_s, n_fills,
                  resolved, resolution_ts, last_ts, first_ts
           FROM positions ORDER BY wallet, period"""
    )

    def groups():
        key, buf = None, []
        for r in cur:
            k = (r["wallet"], r["period"])
            if k != key:
                if key:
                    yield key, buf
                key, buf = k, []
            buf.append(r)
        if key:
            yield key, buf

    n_written = 0
    for (wallet, period), ps in groups():
        scoreable = [p for p in ps if p["resolved"] == 1 and p["return_per_dollar"] is not None]
        n_trades = sum(p["n_fills"] for p in ps)
        n_markets = len({p["condition_id"] for p in ps})

        rets = [p["return_per_dollar"] for p in scoreable]
        pnls = [p["net_pnl"] for p in scoreable]
        caps = [p["capital_at_risk"] for p in scoreable if p["capital_at_risk"]]

        if len(rets) >= 2:
            mean_r = statistics.fmean(rets)
            sd = statistics.stdev(rets)
            t = mean_r / (sd / math.sqrt(len(rets))) if sd > 0 else None
        elif len(rets) == 1:
            mean_r, sd, t = rets[0], None, None
        else:
            mean_r, sd, t = None, None, None

        top1, top5 = concentration(pnls) if pnls else (None, None)

        by_cat = {c: 0.0 for c in config.CATEGORIES}
        for p in scoreable:
            by_cat[cats.get(p["condition_id"], "other")] += p["net_pnl"]

        holds = [p["holding_period_s"] for p in ps if p["holding_period_s"] is not None]
        med_hold = int(statistics.median(holds)) if holds else None

        ordered = sorted(scoreable, key=lambda p: p["resolution_ts"] or p["last_ts"] or 0)
        dd = max_drawdown([p["net_pnl"] for p in ordered]) if ordered else None

        if wallet in chain_maker and chain_maker[wallet][1] >= config.MAKER_PCT_MIN_SAMPLE:
            mk, mn = chain_maker[wallet]
        else:
            mk, mn = maker.get(wallet, (0, 0))
        maker_pct = (mk / mn) if mn >= config.MAKER_PCT_MIN_SAMPLE else None

        ts_all = [p["first_ts"] for p in ps] + [p["last_ts"] for p in ps]
        days = max(1, (max(ts_all) - min(ts_all)) // 86400) if ts_all else 1
        net_total = sum(pnls) if pnls else None

        # Capital-weighted return: total net P&L over total capital at risk. This
        # is what a copier allocating proportionally actually earns, and it is the
        # PRIMARY metric. The equal-weighted mean above treats a $0.15 lottery
        # ticket returning +99x the same as a properly sized position, which made
        # wallets that spray tiny stakes at 1-cent longshots look like the best
        # traders on the platform: one showed +5.43 mean return per dollar in
        # period A while actually losing $5,730 over the same positions.
        # Must be computed AFTER net_total exists -- reading it earlier silently
        # picks up the previous wallet's value instead of erroring.
        cap_total = sum(caps) if caps else None
        cap_w = (net_total / cap_total) if (cap_total and net_total is not None and cap_total > 0) else None

        con.execute(
            """INSERT OR REPLACE INTO wallet_metrics
               (wallet,period,n_trades,n_markets,n_positions,n_resolved,capital_at_risk,
                net_pnl,gross_pnl,fees_paid,mean_ret_per_dollar,sd_ret,t_stat,
                cap_weighted_ret,t_stat_reliable,top1_profit_share,top5pct_profit_share,maker_pct,
                maker_pct_n,api_completeness,median_hold_s,max_drawdown,pnl_sports,pnl_politics,
                pnl_crypto,pnl_other,days_active,pnl_per_day,is_market_maker,mm_reasons)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,NULL,NULL)""",
            (
                wallet, period, n_trades, n_markets, len(ps), len(scoreable),
                sum(caps) if caps else None, net_total,
                sum(p["gross_pnl"] for p in scoreable) if scoreable else None,
                sum(p["fees_paid"] or 0 for p in ps),
                mean_r, sd, t,
                cap_w,
                1 if len(rets) >= config.MIN_TRADES_FOR_TSTAT else 0,
                top1, top5, maker_pct, mn,
                (1.0 - maker_pct) if maker_pct is not None else None,
                med_hold, dd,
                by_cat["sports"], by_cat["politics"], by_cat["crypto"], by_cat["other"],
                days, (net_total / days) if net_total is not None else None,
            ),
        )
        n_written += 1

    rcon.close()
    con.commit()
    LOGGER.info("wrote %d wallet-period metric rows", n_written)
    for r in con.execute(
        """SELECT period, COUNT(*) n,
                  SUM(CASE WHEN n_resolved>=? THEN 1 ELSE 0 END) usable,
                  SUM(t_stat_reliable) reliable
           FROM wallet_metrics GROUP BY period""", (config.MIN_RESOLVED_POSITIONS,)
    ):
        LOGGER.info("  period %s: %d wallets, %d with >=%d resolved positions, %d with reliable t-stat",
                    r["period"], r["n"], r["usable"] or 0, config.MIN_RESOLVED_POSITIONS, r["reliable"] or 0)
    db.log_event(con, JOB, "done", f"{n_written} rows")
    con.close()


if __name__ == "__main__":
    sys.exit(main())
