"""Walk-forward validation of a copy strategy. The only honest test available.

The filter search has a leak that is easy to miss: the promising combination was
picked from a table that already showed its holdout result. Once you have looked
at the holdout, it is no longer a holdout. A single train/test split can only be
used once, and the search already spent it.

Walk-forward spends nothing. The year is cut into consecutive windows; at each
step wallets are ranked on the window that just ended and the strategy is scored
on the window that follows, which the ranking could not have seen. Repeating that
across every step gives several genuinely out-of-sample results instead of one,
and shows whether the strategy works repeatedly or worked once.

Each fold reports:
  - the return of the selected wallets under the filter
  - the same filter applied to the WHOLE panel (does wallet selection add
    anything, or is the filter alone doing the work?)
  - the return with the fold's single best wallet removed (is it one wallet again?)
"""

import json
import sys

import config
from pmlib import db, log, stats

LOGGER = log.get("walkfwd")

N_FOLDS = 6
DEFAULT = {"metric": "net_pnl", "n_wallets": 10, "lo": 0.5, "hi": 0.8, "min_size": 500.0}
MIN_POSITIONS_PER_FOLD = 20


def windows():
    lo, hi = config.WINDOW_START_TS, config.WINDOW_END_TS
    step = (hi - lo) // N_FOLDS
    return [(lo + i * step, lo + (i + 1) * step) for i in range(N_FOLDS)]


def rank_wallets(con, lo, hi, metric, n, exclude_mm=True):
    """Rank by realised performance INSIDE [lo,hi) only -- never the future fold."""
    agg = con.execute(
        """SELECT p.wallet,
                  SUM(p.net_pnl) pnl,
                  SUM(p.capital_at_risk) cap,
                  COUNT(*) n
           FROM positions p
           WHERE p.resolved=1 AND p.first_ts>=? AND p.first_ts<?
             AND p.capital_at_risk IS NOT NULL AND p.capital_at_risk>0
           GROUP BY p.wallet HAVING n >= ?""",
        (lo, hi, config.MIN_RESOLVED_POSITIONS),
    ).fetchall()
    mm = {r["wallet"] for r in con.execute(
        "SELECT DISTINCT wallet FROM wallet_metrics WHERE is_market_maker=1")} if exclude_mm else set()
    incomplete = {r["wallet"] for r in con.execute(
        "SELECT DISTINCT wallet FROM wallet_metrics WHERE api_completeness IS NOT NULL AND api_completeness < ?",
        (config.API_COMPLETENESS_FLOOR,))}
    rows = [r for r in agg if r["wallet"] not in mm and r["wallet"] not in incomplete]

    def key(r):
        if metric == "net_pnl":
            return r["pnl"]
        if metric == "cap_weighted_ret":
            return r["pnl"] / r["cap"] if r["cap"] else -1e9
        if metric == "pnl_per_day":
            return r["pnl"] / max((hi - lo) / 86400.0, 1)
        return r["pnl"]

    rows.sort(key=key, reverse=True)
    return [r["wallet"] for r in rows[:n]]


def score(con, wallets, lo, hi, cfg, whole_panel=False):
    if whole_panel:
        r = con.execute(
            """SELECT COUNT(*) n, SUM(net_pnl) p, SUM(capital_at_risk) c FROM positions
               WHERE resolved=1 AND first_ts>=? AND first_ts<? AND capital_at_risk>=?
                 AND entry_price>=? AND entry_price<?""",
            (lo, hi, cfg["min_size"], cfg["lo"], cfg["hi"])).fetchone()
        return (r["n"], r["c"] or 0.0, r["p"] or 0.0,
                (r["p"] / r["c"]) if r["c"] else None, None)
    if not wallets:
        return 0, 0.0, 0.0, None, None
    q = ",".join("?" * len(wallets))
    rows = con.execute(
        f"""SELECT wallet, net_pnl, capital_at_risk FROM positions
            WHERE resolved=1 AND first_ts>=? AND first_ts<? AND capital_at_risk>=?
              AND entry_price>=? AND entry_price<? AND wallet IN ({q})""",
        [lo, hi, cfg["min_size"], cfg["lo"], cfg["hi"]] + list(wallets)).fetchall()
    if not rows:
        return 0, 0.0, 0.0, None, None
    cap = sum(r["capital_at_risk"] for r in rows)
    pnl = sum(r["net_pnl"] for r in rows)
    per = {}
    for r in rows:
        d = per.setdefault(r["wallet"], [0.0, 0.0])
        d[0] += r["net_pnl"]
        d[1] += r["capital_at_risk"]
    ex = None
    if per:
        bw = max(per, key=lambda w: per[w][0])
        dc = cap - per[bw][1]
        if dc > 0:
            ex = (pnl - per[bw][0]) / dc
    return len(rows), cap, pnl, (pnl / cap if cap else None), ex


def run(con, cfg):
    wins = windows()
    folds = []
    for i in range(len(wins) - 1):
        tr_lo, tr_hi = wins[i]
        te_lo, te_hi = wins[i + 1]
        ws = rank_wallets(con, tr_lo, tr_hi, cfg["metric"], cfg["n_wallets"])
        n, cap, pnl, ret, ex = score(con, ws, te_lo, te_hi, cfg)
        pn, pcap, ppnl, pret, _ = score(con, None, te_lo, te_hi, cfg, whole_panel=True)
        folds.append({
            "fold": i + 1, "train": [tr_lo, tr_hi], "test": [te_lo, te_hi],
            "n_selected": len(ws), "n_positions": n, "capital": cap, "pnl": pnl,
            "ret": ret, "ret_ex_best": ex,
            "panel_n": pn, "panel_capital": pcap, "panel_ret": pret,
            "edge_over_panel": (ret - pret) if (ret is not None and pret is not None) else None,
        })
    return folds


def main():
    con = db.init()
    import datetime as dt
    cfgs = {
        "candidate (net_pnl/10/0.5-0.8/$500)": DEFAULT,
        "wider band (0.4-0.9)": {**DEFAULT, "lo": 0.4, "hi": 0.9},
        "more wallets (50)": {**DEFAULT, "n_wallets": 50},
        "no price filter": {**DEFAULT, "lo": 0.0, "hi": 1.0},
        "no size filter": {**DEFAULT, "min_size": 0.0},
        "rank by cap_weighted_ret": {**DEFAULT, "metric": "cap_weighted_ret"},
    }
    out = {}
    for name, cfg in cfgs.items():
        folds = run(con, cfg)
        usable = [f for f in folds if f["ret"] is not None and f["n_positions"] >= MIN_POSITIONS_PER_FOLD]
        LOGGER.info("=== %s ===", name)
        for f in folds:
            d0 = dt.datetime.utcfromtimestamp(f["test"][0]).date()
            d1 = dt.datetime.utcfromtimestamp(f["test"][1]).date()
            if f["ret"] is None or f["n_positions"] < MIN_POSITIONS_PER_FOLD:
                LOGGER.info("   fold %d %s..%s  too few positions (%d)", f["fold"], d0, d1, f["n_positions"])
                continue
            LOGGER.info("   fold %d %s..%s  strategy %+7.2f%%  panel %+6.2f%%  edge %+7.2f%%  "
                        "exBest %+7.2f%%  n=%-5d cap=$%s",
                        f["fold"], d0, d1, 100 * f["ret"], 100 * f["panel_ret"],
                        100 * f["edge_over_panel"],
                        100 * (f["ret_ex_best"] if f["ret_ex_best"] is not None else float("nan")),
                        f["n_positions"], f"{f['capital']:,.0f}")
        if usable:
            rets = [f["ret"] for f in usable]
            edges = [f["edge_over_panel"] for f in usable if f["edge_over_panel"] is not None]
            tot_pnl = sum(f["pnl"] for f in usable)
            tot_cap = sum(f["capital"] for f in usable)
            LOGGER.info("   POOLED across %d folds: %+.2f%% on $%.0f | mean fold %+.2f%% | "
                        "folds positive %d/%d | mean edge over panel %+.2f%%",
                        len(usable), 100 * tot_pnl / tot_cap, tot_cap,
                        100 * stats.mean(rets), sum(1 for r in rets if r > 0), len(rets),
                        100 * stats.mean(edges) if edges else float("nan"))
        out[name] = folds
    with open(config.REPORT_DIR / "walk_forward.json", "w") as f:
        json.dump(out, f, indent=1)
    LOGGER.info("wrote %s", config.REPORT_DIR / "walk_forward.json")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
