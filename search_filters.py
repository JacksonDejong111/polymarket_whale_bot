"""Search the copy-strategy space, with a held-out window the search never sees.

The space: which period-A metric ranks wallets, how many wallets to follow, which
categories, which entry-price band, a minimum position size, and whether you
mirror their sizing or bet flat.

Why the holdout matters more than the search. There are ~11k combinations here.
Evaluating all of them on one window and reporting the best is guaranteed to
produce a strategy that looks excellent and is not: with 11k draws, the best
result under a pure-noise null is already large. So:

    wallets are chosen on period A          (never sees B)
    filters are chosen on B1                 (tuning window)
    the winner is then scored on B2          (never touched during the search)

and three things get reported that a normal backtest hides:

  1. B2 performance of the B1 winner -- the only number that means anything.
  2. The rank correlation between B1 and B2 return ACROSS combinations. If
     filter performance does not persist between the two halves, the whole
     exercise is noise no matter how good the winner looks.
  3. Concentration: what the strategy returns with its single best wallet
     removed. Every previous cut of this data collapsed to one wallet.
"""

import itertools
import json
import sys

import config
from pmlib import db, log, stats

LOGGER = log.get("search")

RANK_METRICS = ["t_stat", "cap_weighted_ret", "net_pnl", "pnl_per_day", "mean_ret_per_dollar"]
N_WALLETS = [1, 2, 3, 5, 10, 20, 50, 100]
CATEGORIES = ["all", "sports", "politics", "crypto", "other"]
PRICE_BANDS = {
    "all": (0.0, 1.0),
    "longshot<0.2": (0.0, 0.2),
    "mid 0.2-0.5": (0.2, 0.5),
    "mid 0.5-0.8": (0.5, 0.8),
    "fav>0.8": (0.8, 1.0),
    "no extremes 0.05-0.95": (0.05, 0.95),
    "fav 0.5-0.95": (0.5, 0.95),
}
MIN_SIZES = [0.0, 25.0, 100.0, 500.0]
WEIGHTINGS = ["proportional", "flat"]

# A combination is only reportable if it has enough to say anything in BOTH
# windows. Without this the search returns 3-position flukes.
MIN_POSITIONS = 100
MIN_CAPITAL = 10_000.0


def rankings(con):
    """Top-N wallet lists per period-A metric. Selection never touches period B
    beyond requiring the wallet to still be active enough to score."""
    out = {}
    for m in RANK_METRICS:
        rows = con.execute(
            f"""SELECT a.wallet FROM wallet_metrics a
                JOIN wallet_metrics b ON b.wallet = a.wallet AND b.period='B'
                WHERE a.period='A' AND a.n_resolved >= ? AND b.n_resolved >= ?
                  AND a.is_market_maker = 0 AND b.is_market_maker = 0
                  AND (a.api_completeness IS NULL OR a.api_completeness >= ?)
                  AND a.{m} IS NOT NULL
                ORDER BY a.{m} DESC LIMIT ?""",
            (config.MIN_RESOLVED_POSITIONS, config.MIN_RESOLVED_POSITIONS,
             config.API_COMPLETENESS_FLOOR, max(N_WALLETS)),
        ).fetchall()
        out[m] = [r["wallet"] for r in rows]
    return out


def load_positions(con, wallets, lo, hi):
    """Resolved positions opened in [lo, hi) for the given wallets."""
    if not wallets:
        return []
    q = ",".join("?" * len(wallets))
    rows = con.execute(
        f"""SELECT p.wallet, p.entry_price, p.capital_at_risk, p.net_pnl,
                   p.return_per_dollar, m.category
            FROM positions p LEFT JOIN markets m ON m.condition_id = p.condition_id
            WHERE p.resolved=1 AND p.first_ts>=? AND p.first_ts<? AND p.wallet IN ({q})
              AND p.capital_at_risk IS NOT NULL AND p.capital_at_risk > 0""",
        [lo, hi] + list(wallets),
    ).fetchall()
    return [(r["wallet"], r["entry_price"], r["capital_at_risk"], r["net_pnl"],
             r["return_per_dollar"], r["category"]) for r in rows]


def evaluate(pos, wallets, cat, band, min_size, weighting):
    """Return (return, n_positions, capital, per-wallet pnl dict)."""
    lo_p, hi_p = band
    wset = set(wallets)
    tot_pnl = tot_cap = 0.0
    n = 0
    flat = []
    per_wallet = {}
    for w, entry, capital, pnl, rpd, category in pos:
        if w not in wset:
            continue
        if cat != "all" and category != cat:
            continue
        if entry is None or not (lo_p <= entry < hi_p):
            continue
        if capital < min_size:
            continue
        n += 1
        tot_pnl += pnl
        tot_cap += capital
        if rpd is not None:
            flat.append(rpd)
        d = per_wallet.setdefault(w, [0.0, 0.0])
        d[0] += pnl
        d[1] += capital
    if weighting == "proportional":
        ret = (tot_pnl / tot_cap) if tot_cap > 0 else None
    else:
        ret = stats.mean(flat) if flat else None
    return ret, n, tot_cap, tot_pnl, per_wallet


def main():
    con = db.init()
    mid = config.AB_SPLIT_TS + (config.WINDOW_END_TS - config.AB_SPLIT_TS) // 2
    ranks = rankings(con)
    universe = sorted({w for v in ranks.values() for w in v})
    LOGGER.info("wallet universe across all ranking metrics: %d", len(universe))

    b1 = load_positions(con, universe, config.AB_SPLIT_TS, mid)
    b2 = load_positions(con, universe, mid, config.WINDOW_END_TS)
    LOGGER.info("B1 positions %d | B2 positions %d", len(b1), len(b2))

    combos = list(itertools.product(RANK_METRICS, N_WALLETS, CATEGORIES,
                                    PRICE_BANDS.items(), MIN_SIZES, WEIGHTINGS))
    LOGGER.info("evaluating %d combinations", len(combos))

    results = []
    for metric, nw, cat, (bname, band), msize, weighting in combos:
        ws = ranks[metric][:nw]
        r1, n1, c1, p1, pw1 = evaluate(b1, ws, cat, band, msize, weighting)
        if r1 is None or n1 < MIN_POSITIONS or c1 < MIN_CAPITAL:
            continue
        r2, n2, c2, p2, pw2 = evaluate(b2, ws, cat, band, msize, weighting)
        if r2 is None or n2 < MIN_POSITIONS or c2 < MIN_CAPITAL:
            continue
        # concentration in the holdout: drop the single best wallet
        if pw2:
            best_w = max(pw2, key=lambda w: pw2[w][0])
            dp = p2 - pw2[best_w][0]
            dc = c2 - pw2[best_w][1]
            r2_ex = (dp / dc) if dc > 0 else None
        else:
            r2_ex = None
        results.append({
            "metric": metric, "n_wallets": nw, "category": cat, "band": bname,
            "min_size": msize, "weighting": weighting,
            "b1_ret": r1, "b1_n": n1, "b1_cap": c1, "b1_pnl": p1,
            "b2_ret": r2, "b2_n": n2, "b2_cap": c2, "b2_pnl": p2,
            "b2_ret_ex_best": r2_ex,
            "b2_n_wallets_used": len(pw2),
        })

    LOGGER.info("%d combinations met the sample floors (>=%d positions and >=$%s in BOTH windows)",
                len(results), MIN_POSITIONS, f"{MIN_CAPITAL:,.0f}")
    if not results:
        LOGGER.error("nothing survived the sample floors")
        return 1

    # ---- the diagnostic that decides whether any of this is real ----
    x = [r["b1_ret"] for r in results]
    y = [r["b2_ret"] for r in results]
    rho = stats.spearman(x, y)
    pval = stats.spearman_pvalue(rho, len(results))
    LOGGER.info("PERSISTENCE OF FILTER PERFORMANCE: Spearman rho(B1, B2) = %+.4f (p=%.3g, n=%d)",
                rho, pval if pval is not None else float("nan"), len(results))

    by_b1 = sorted(results, key=lambda r: -r["b1_ret"])
    winner = by_b1[0]
    LOGGER.info("B1 winner: %s", {k: winner[k] for k in
                                  ("metric", "n_wallets", "category", "band", "min_size", "weighting")})
    LOGGER.info("   B1 %.2f%% on $%.0f  ->  B2 %.2f%% on $%.0f (ex best wallet %.2f%%)",
                100 * winner["b1_ret"], winner["b1_cap"], 100 * winner["b2_ret"],
                winner["b2_cap"], 100 * (winner["b2_ret_ex_best"] or 0))

    # What does picking the B1 winner buy you over picking at random?
    med_b2 = stats.median(y)
    top50_b2 = stats.median([r["b2_ret"] for r in by_b1[:50]])
    LOGGER.info("   median B2 across ALL combos: %.2f%% | median B2 of the top-50-by-B1: %.2f%%",
                100 * med_b2, 100 * top50_b2)

    out = {
        "n_combinations_evaluated": len(combos),
        "n_combinations_valid": len(results),
        "persistence_rho_b1_b2": rho,
        "persistence_p": pval,
        "median_b2_all_combos": med_b2,
        "median_b2_top50_by_b1": top50_b2,
        "b1_winner": winner,
        "top_by_b1": by_b1[:25],
        "top_by_b2": sorted(results, key=lambda r: -r["b2_ret"])[:25],
        "all": results,
    }
    config.REPORT_DIR.mkdir(parents=True, exist_ok=True)
    with open(config.REPORT_DIR / "filter_search.json", "w") as f:
        json.dump(out, f, indent=1)
    LOGGER.info("wrote %s", config.REPORT_DIR / "filter_search.json")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
