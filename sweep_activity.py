"""Does a long lookback need an activity check?

sweep_final.py found ten wallets ranked on 180 days, with both trade rules, the
most robust structure tested. But six months of history picks wallets that have
since stopped: at the end of the data, three of the top ten over 180 days had not
entered a position since March or April. A dormant wallet costs nothing in a
backtest -- it simply contributes no positions -- but it turns a list of ten into
a list of seven and concentrates the book on the rest.

Here each selected wallet must have entered at least one copyable position
(moneyline, 0.30-0.90, their stake >= $50) in the 14 or 30 days before the
ranking, and places it vacates are filled from further down. Whether that helps
depends on whether the replacements are as good as the wallets that went quiet.
"""

import sys

import sweep_common as sc
from sweep_final import LIVE_BAND, OFFSETS, WIDE, comp, in_band, losing_comps, phase_stats
from sweep_streak_robust import history, streak

N = 10
SCAN = 60
LOOKBACKS = [120, 180]
ACTIVE = [None, 30, 14]


def active_since(con, ws, lo, hi):
    if not ws:
        return set()
    q = ",".join("?" * len(ws))
    return {r["w"] for r in con.execute(
        "SELECT DISTINCT p.wallet w FROM positions p "
        "JOIN market_kind k ON k.condition_id=p.condition_id "
        "WHERE p.first_ts>=? AND p.first_ts<? AND p.capital_at_risk>=? "
        "  AND p.entry_price BETWEEN ? AND ? AND k.kind='moneyline' "
        f"  AND p.wallet IN ({q})",
        [lo, hi, sc.MIN_STAKE, sc.LO, sc.HI] + list(ws))}


def main():
    con = sc.connect()
    bad = sc.banned(con)
    wins = sc.windows()
    start = wins[1][0]
    step = wins[1][0] - wins[0][0]
    nf = len(wins) - 1

    print(f"ranking on settled outcomes only; top {N}; re-rank every 61 days; 6 schedule phases; "
          f"moneyline, {LIVE_BAND[0]:.2f}-{LIVE_BAND[1]:.2f}, their stake >= ${sc.MIN_STAKE:.0f}\n")
    w = 44
    head = (f"{'':<{w}}{'mean':>8}{'worst phase':>13}{'phases+':>9}{'ex-best':>9}"
            f"{'worst fold':>12}{'top wallet':>12}{'positions/fold':>16}")
    for lb in LOOKBACKS:
        print(f"{N} WALLETS, {lb}-DAY LOOKBACK")
        print(head)
        print("-" * len(head))
        for act in ACTIVE:
            res = {"copy everything": [], "both rules": []}
            dormant, reranks = 0, 0
            for off in OFFSETS:
                folds = {k: [[] for _ in range(nf)] for k in res}
                cuts = sc.schedule(wins, 61, off)
                for t, t1 in zip(cuts, cuts[1:]):
                    order = sc.ranked(con, t - lb * sc.DAY, t, bad, known_by=t)
                    if act:
                        top = order[:SCAN]
                        alive = active_since(con, top, t - act * sc.DAY, t)
                        ws = [x for x in top if x in alive][:N]
                    else:
                        ws = order[:N]
                        dormant += N - len(active_since(con, ws, t - 30 * sc.DAY, t))
                        reranks += 1
                    train = [r for r in sc.copy_rows(con, ws, t - lb * sc.DAY, t, band=WIDE)
                             if in_band(r, LIVE_BAND)]
                    test = sc.copy_rows(con, ws, t, t1)
                    skip = {(r["w"], r["tok"]) for r in streak(test, history(train + test), 2)[1]}
                    losers = losing_comps(train, t)
                    for r in test:
                        f = int((r["ts"] - start) // step)
                        folds["copy everything"][f].append(r)
                        if (r["w"], r["tok"]) not in skip and comp(r) not in losers:
                            folds["both rules"][f].append(r)
                for k in res:
                    res[k].append(phase_stats(folds[k]))
            label = "no activity check" if act is None else f"active in the last {act} days"
            for k, ps in res.items():
                rets = [p["ret"] for p in ps]
                exb = [p["ex_best"] for p in ps if p["ex_best"] is not None]
                print(f"  {label + ', ' + k:<{w - 2}}{100 * sum(rets) / len(rets):>7.2f}%"
                      f"{100 * min(rets):>12.2f}%{f'{sum(1 for x in rets if x > 0)}/{len(rets)}':>9}"
                      f"{100 * sum(exb) / len(exb):>8.2f}%"
                      f"{100 * min(p['worst_fold'] for p in ps):>11.2f}%"
                      f"{100 * sum(p['top_share'] for p in ps) / len(ps):>11.0f}%"
                      f"{sum(p['n'] for p in ps) / len(ps):>16,.0f}")
            if act is None:
                print(f"  ({dormant / reranks:.1f} of the top {N} had no copyable entry in the 30 days "
                      f"before an average ranking)")
        print()
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
