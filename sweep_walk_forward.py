"""Sweep the strategy space under walk-forward validation.

The point is not to find the single best configuration -- with enough
configurations one always looks good. The point is the DISTRIBUTION. If a real
effect exists, most sensible configurations should be positive and the best one
should sit in a crowd. If only the winner works, it is selection and nothing
else, and the correct conclusion is that there is no strategy here.

So this reports, over 5 consecutive out-of-sample folds:
  - the share of configurations that are pooled-positive
  - the share whose edge over the whole-panel baseline is positive
  - the share positive in all 5 folds
  - the best, with its per-fold detail and its result minus its best wallet

Positions and rankings are computed once per fold and reused, so a few hundred
configurations cost about the same as one.
"""

import itertools
import json
import sys

import config
from pmlib import db, log, stats

LOGGER = log.get("sweep")

N_FOLDS = 6
METRICS = ["net_pnl", "pnl_per_day", "cap_weighted_ret"]
N_WALLETS = [3, 5, 10, 15, 20, 30]
BANDS = {"all": (0.0, 1.0), "0.3-0.9": (0.3, 0.9), "0.4-0.9": (0.4, 0.9),
         "0.5-0.8": (0.5, 0.8), "0.2-0.8": (0.2, 0.8), "0.5-0.95": (0.5, 0.95)}
MIN_SIZES = [0.0, 100.0, 500.0]
CATEGORIES = ["all", "sports", "politics", "other"]
MIN_POS_PER_FOLD = 25


def windows():
    lo, hi = config.WINDOW_START_TS, config.WINDOW_END_TS
    step = (hi - lo) // N_FOLDS
    return [(lo + i * step, lo + (i + 1) * step) for i in range(N_FOLDS)]


def load_fold(con, lo, hi, excluded):
    rows = con.execute(
        """SELECT p.wallet, p.entry_price, p.capital_at_risk, p.net_pnl, m.category
           FROM positions p LEFT JOIN markets m ON m.condition_id = p.condition_id
           WHERE p.resolved=1 AND p.first_ts>=? AND p.first_ts<?
             AND p.capital_at_risk IS NOT NULL AND p.capital_at_risk>0""",
        (lo, hi)).fetchall()
    return [(r["wallet"], r["entry_price"], r["capital_at_risk"], r["net_pnl"], r["category"])
            for r in rows if r["wallet"] not in excluded]


def rank_all(pos, metric, days):
    """Full ranked wallet list for one fold and one metric.

    Computed ONCE per (fold, metric) and sliced for each n_wallets. Recomputing
    it per configuration means 6,480 passes over up to 1.4M positions instead of
    18, which is the difference between minutes and hours.
    """
    agg = {}
    for w, e, cap, pnl, cat in pos:
        d = agg.setdefault(w, [0.0, 0.0, 0])
        d[0] += pnl
        d[1] += cap
        d[2] += 1
    rows = [(w, v) for w, v in agg.items() if v[2] >= config.MIN_RESOLVED_POSITIONS]

    def key(item):
        pnl, cap, cnt = item[1]
        if metric == "net_pnl":
            return pnl
        if metric == "pnl_per_day":
            return pnl / max(days, 1)
        return pnl / cap if cap else -1e9

    rows.sort(key=key, reverse=True)
    return [w for w, _ in rows]


def ev(pos, wset, cat, band, ms):
    lo_p, hi_p = band
    cap = pnl = 0.0
    n = 0
    per = {}
    for w, e, c, p, category in pos:
        if w not in wset or c < ms or e is None or not (lo_p <= e < hi_p):
            continue
        if cat != "all" and category != cat:
            continue
        n += 1
        cap += c
        pnl += p
        d = per.setdefault(w, [0.0, 0.0])
        d[0] += p
        d[1] += c
    if cap <= 0:
        return None
    ex = None
    if per:
        bw = max(per, key=lambda w: per[w][0])
        dc = cap - per[bw][1]
        if dc > 0:
            ex = (pnl - per[bw][0]) / dc
    return {"n": n, "cap": cap, "pnl": pnl, "ret": pnl / cap, "ex": ex}


def panel_ret(pos, cat, band, ms):
    lo_p, hi_p = band
    cap = pnl = 0.0
    for w, e, c, p, category in pos:
        if c < ms or e is None or not (lo_p <= e < hi_p):
            continue
        if cat != "all" and category != cat:
            continue
        cap += c
        pnl += p
    return (pnl / cap) if cap > 0 else None


def main():
    con = db.init()
    excluded = {r["wallet"] for r in con.execute(
        """SELECT DISTINCT wallet FROM wallet_metrics
           WHERE is_market_maker=1
              OR (api_completeness IS NOT NULL AND api_completeness < ?)""",
        (config.API_COMPLETENESS_FLOOR,))}
    LOGGER.info("excluded (market-maker-like or API-incomplete): %d wallets", len(excluded))

    wins = windows()
    folds = [load_fold(con, lo, hi, excluded) for lo, hi in wins]
    LOGGER.info("fold position counts: %s", [len(f) for f in folds])

    # Precompute the ranked wallet list once per (fold, metric).
    ranked = {}
    for i in range(len(wins) - 1):
        days = (wins[i][1] - wins[i][0]) / 86400.0
        for m in METRICS:
            ranked[(i, m)] = rank_all(folds[i], m, days)
    LOGGER.info("precomputed %d fold/metric rankings", len(ranked))

    combos = list(itertools.product(METRICS, N_WALLETS, BANDS.items(), MIN_SIZES, CATEGORIES))
    LOGGER.info("sweeping %d configurations over %d out-of-sample folds", len(combos), len(wins) - 1)

    results = []
    for metric, nw, (bname, band), ms, cat in combos:
        per_fold = []
        ok = True
        for i in range(len(wins) - 1):
            ws = set(ranked[(i, metric)][:nw])
            r = ev(folds[i + 1], ws, cat, band, ms)
            if r is None or r["n"] < MIN_POS_PER_FOLD:
                ok = False
                break
            r["panel"] = panel_ret(folds[i + 1], cat, band, ms)
            r["edge"] = (r["ret"] - r["panel"]) if r["panel"] is not None else None
            per_fold.append(r)
        if not ok or len(per_fold) < 5:
            continue
        tot_pnl = sum(f["pnl"] for f in per_fold)
        tot_cap = sum(f["cap"] for f in per_fold)
        rets = [f["ret"] for f in per_fold]
        edges = [f["edge"] for f in per_fold if f["edge"] is not None]
        exs = [f["ex"] for f in per_fold if f["ex"] is not None]
        results.append({
            "metric": metric, "n_wallets": nw, "band": bname, "min_size": ms, "category": cat,
            "pooled_ret": tot_pnl / tot_cap, "pooled_cap": tot_cap, "pooled_pnl": tot_pnl,
            "mean_fold_ret": stats.mean(rets), "folds_positive": sum(1 for r in rets if r > 0),
            "mean_edge": stats.mean(edges) if edges else None,
            "edges_positive": sum(1 for e in edges if e > 0),
            "mean_ex_best": stats.mean(exs) if exs else None,
            "all_folds_positive": all(r > 0 for r in rets),
            "per_fold": per_fold,
        })

    if not results:
        LOGGER.error("no configuration produced 5 usable folds")
        return 1

    n = len(results)
    pos = sum(1 for r in results if r["pooled_ret"] > 0)
    edge_pos = sum(1 for r in results if (r["mean_edge"] or 0) > 0)
    all5 = sum(1 for r in results if r["all_folds_positive"])
    LOGGER.info("--- DISTRIBUTION over %d viable configurations ---", n)
    LOGGER.info("   pooled return positive : %d/%d (%.0f%%)", pos, n, 100 * pos / n)
    LOGGER.info("   edge over panel positive: %d/%d (%.0f%%)", edge_pos, n, 100 * edge_pos / n)
    LOGGER.info("   positive in ALL 5 folds : %d/%d (%.0f%%)", all5, n, 100 * all5 / n)
    q = sorted(r["pooled_ret"] for r in results)
    LOGGER.info("   pooled return decile spread: p10 %+.2f%%  median %+.2f%%  p90 %+.2f%%",
                100 * q[int(.1 * n)], 100 * q[n // 2], 100 * q[int(.9 * n)])

    best = max(results, key=lambda r: r["pooled_ret"])
    LOGGER.info("--- BEST by pooled return ---")
    LOGGER.info("   %s / %dw / %s / min$%.0f / %s", best["metric"], best["n_wallets"],
                best["band"], best["min_size"], best["category"])
    LOGGER.info("   pooled %+.2f%% on $%s | mean fold %+.2f%% | folds+ %d/5 | mean edge %+.2f%% | mean exBest %+.2f%%",
                100 * best["pooled_ret"], f"{best['pooled_cap']:,.0f}", 100 * best["mean_fold_ret"],
                best["folds_positive"], 100 * (best["mean_edge"] or 0), 100 * (best["mean_ex_best"] or 0))
    for i, f in enumerate(best["per_fold"], 1):
        LOGGER.info("     fold %d: %+7.2f%%  panel %+6.2f%%  edge %+7.2f%%  exBest %+7.2f%%  n=%-5d cap=$%s",
                    i, 100 * f["ret"], 100 * (f["panel"] or 0), 100 * (f["edge"] or 0),
                    100 * (f["ex"] if f["ex"] is not None else float("nan")), f["n"], f"{f['cap']:,.0f}")

    # most robust: highest mean edge among those positive in all folds and not
    # dependent on a single wallet
    robust = [r for r in results if r["all_folds_positive"] and (r["mean_ex_best"] or -1) > 0]
    LOGGER.info("--- configurations positive in all 5 folds AND still positive without their best wallet: %d ---",
                len(robust))
    for r in sorted(robust, key=lambda r: -(r["mean_edge"] or 0))[:10]:
        LOGGER.info("   %-18s %2dw %-9s min$%-5.0f %-8s | pooled %+6.2f%% | edge %+6.2f%% | exBest %+6.2f%% | $%s",
                    r["metric"], r["n_wallets"], r["band"], r["min_size"], r["category"],
                    100 * r["pooled_ret"], 100 * (r["mean_edge"] or 0), 100 * (r["mean_ex_best"] or 0),
                    f"{r['pooled_cap']:,.0f}")

    out = {"n_viable": n, "pooled_positive": pos, "edge_positive": edge_pos,
           "all5_positive": all5, "best": best, "robust": robust,
           "all": [{k: v for k, v in r.items() if k != "per_fold"} for r in results]}
    with open(config.REPORT_DIR / "sweep_walk_forward.json", "w") as f:
        json.dump(out, f, indent=1)
    LOGGER.info("wrote %s", config.REPORT_DIR / "sweep_walk_forward.json")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
