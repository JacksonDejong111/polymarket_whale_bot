"""Per-candidate deep dive over the last three months, plus the mix question.

Runs only on wallets that survived the gate. Two parts:

1. Per-candidate: every position opened in the last 90 days, with entry, size,
   outcome, fees, realised P&L and holding period, aggregated by category and by
   entry-price bucket. Answers "what is this wallet actually doing".

2. The mix: whether combining candidates helps. Copying several wallets only
   diversifies if their returns are not the same bet in different clothes. If
   their position-level returns are highly correlated -- or worse, if they are
   all in the same markets -- then following ten of them is following one of
   them with extra fees. That is the most likely explanation for the original
   bot underperforming, so it is measured rather than assumed.
"""

import json
import statistics
import sys
from collections import defaultdict

import config
from pmlib import db, log, stats

LOGGER = log.get("candidates")
JOB = "candidates"

LOOKBACK_DAYS = 90
PRICE_BUCKETS = [(0.0, 0.1), (0.1, 0.25), (0.25, 0.5), (0.5, 0.75), (0.75, 0.9), (0.9, 1.0)]


def bucket(p):
    for lo, hi in PRICE_BUCKETS:
        if lo <= p < hi:
            return f"{lo:.2f}-{hi:.2f}"
    return "1.00"


def candidate_wallets(con):
    return [r["key"] for r in con.execute(
        "SELECT key FROM collection_state WHERE job=? AND status='done'", (JOB,))]


def per_candidate(con, wallet, since):
    rows = con.execute(
        """SELECT p.*, m.category, m.question FROM positions p
           LEFT JOIN markets m ON m.condition_id=p.condition_id
           WHERE p.wallet=? AND p.first_ts>=? ORDER BY p.first_ts""",
        (wallet, since),
    ).fetchall()
    scored = [r for r in rows if r["resolved"] == 1 and r["return_per_dollar"] is not None]
    if not scored:
        return None

    pnls = [r["net_pnl"] for r in scored]
    rets = [r["return_per_dollar"] for r in scored]
    wins = [r for r in scored if r["net_pnl"] > 0]

    by_cat = defaultdict(lambda: [0, 0.0, 0])
    for r in scored:
        c = by_cat[r["category"] or "other"]
        c[0] += 1
        c[1] += r["net_pnl"]
        c[2] += 1 if r["net_pnl"] > 0 else 0
    by_bucket = defaultdict(lambda: [0, 0.0, 0])
    for r in scored:
        if r["entry_price"] is None:
            continue
        b = by_bucket[bucket(r["entry_price"])]
        b[0] += 1
        b[1] += r["net_pnl"]
        b[2] += 1 if r["net_pnl"] > 0 else 0

    top = sorted(scored, key=lambda r: r["net_pnl"], reverse=True)
    return {
        "wallet": wallet,
        "n_positions": len(rows),
        "n_scored": len(scored),
        "win_rate": len(wins) / len(scored),
        "net_pnl": sum(pnls),
        "capital_at_risk": sum(r["capital_at_risk"] or 0 for r in scored),
        "fees": sum(r["fees_paid"] or 0 for r in scored),
        "mean_ret": statistics.fmean(rets),
        "median_ret": statistics.median(rets),
        "t_stat": (statistics.fmean(rets) / (statistics.stdev(rets) / len(rets) ** 0.5))
                  if len(rets) > 2 and statistics.stdev(rets) > 0 else None,
        "median_hold_h": statistics.median(
            [r["holding_period_s"] for r in scored if r["holding_period_s"] is not None]) / 3600
            if any(r["holding_period_s"] is not None for r in scored) else None,
        "by_category": {k: {"n": v[0], "pnl": v[1], "win_rate": v[2] / v[0]} for k, v in by_cat.items()},
        "by_entry_price": {k: {"n": v[0], "pnl": v[1], "win_rate": v[2] / v[0]} for k, v in by_bucket.items()},
        "best": [{"q": (r["question"] or "")[:70], "pnl": r["net_pnl"],
                  "entry": r["entry_price"], "ret": r["return_per_dollar"]} for r in top[:5]],
        "worst": [{"q": (r["question"] or "")[:70], "pnl": r["net_pnl"],
                   "entry": r["entry_price"], "ret": r["return_per_dollar"]} for r in top[-5:]],
    }


def mix_analysis(con, wallets, since):
    """Do these wallets actually diversify each other?"""
    series = {}
    for w in wallets:
        rows = con.execute(
            """SELECT condition_id, return_per_dollar FROM positions
               WHERE wallet=? AND first_ts>=? AND resolved=1
                 AND return_per_dollar IS NOT NULL""", (w, since)).fetchall()
        if len(rows) >= 10:
            series[w] = {r["condition_id"]: r["return_per_dollar"] for r in rows}
    if len(series) < 2:
        return {"usable": False, "reason": "fewer than 2 candidates with 10+ scored positions"}

    ws = sorted(series)
    overlaps, corrs = [], []
    for i in range(len(ws)):
        for j in range(i + 1, len(ws)):
            a, b = series[ws[i]], series[ws[j]]
            common = set(a) & set(b)
            union = set(a) | set(b)
            overlaps.append(len(common) / max(len(union), 1))
            if len(common) >= 8:
                c = stats.pearson([a[k] for k in common], [b[k] for k in common])
                if c is not None:
                    corrs.append(c)
    return {
        "usable": True,
        "n_candidates": len(ws),
        "median_market_overlap": stats.median(overlaps),
        "max_market_overlap": max(overlaps) if overlaps else None,
        "n_pairs_with_overlap": len(corrs),
        "median_return_correlation": stats.median(corrs) if corrs else None,
        "interpretation": (
            "high overlap or high correlation means these wallets are one bet, not several; "
            "combining them adds fees without adding diversification"
        ),
    }


def main():
    con = db.init()
    ws = candidate_wallets(con)
    if not ws:
        LOGGER.error("no candidate wallets recorded. This runs only on gate survivors.")
        return 1
    since = config.WINDOW_END_TS - LOOKBACK_DAYS * 86400
    LOGGER.info("analysing %d candidates over the last %d days", len(ws), LOOKBACK_DAYS)

    out = []
    for w in ws:
        d = per_candidate(con, w, since)
        if d is None:
            LOGGER.info("  %s: no scored positions in the last %d days", w, LOOKBACK_DAYS)
            continue
        out.append(d)
        LOGGER.info("  %s n=%d win=%.2f pnl=%+.0f meanret=%+.4f t=%s",
                    w, d["n_scored"], d["win_rate"], d["net_pnl"], d["mean_ret"],
                    f"{d['t_stat']:+.2f}" if d["t_stat"] else "n/a")

    mix = mix_analysis(con, ws, since)
    config.REPORT_DIR.mkdir(parents=True, exist_ok=True)
    with open(config.REPORT_DIR / "candidates.json", "w") as f:
        json.dump({"lookback_days": LOOKBACK_DAYS, "candidates": out, "mix": mix}, f, indent=1)
    LOGGER.info("mix: %s", mix)
    LOGGER.info("wrote %s", config.REPORT_DIR / "candidates.json")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
