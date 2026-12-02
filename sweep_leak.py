"""Where does the ranking leak come from, and how much of the result is it?

sweep_rebalance.py found that ranking only on outcomes settled before the ranking
moment drops the live rule from 10.66% to 8.36%. Every earlier sweep ranked on
all outcomes of positions ENTERED in the window, including ones that settled
after it closed. Two very different things could be behind that:

  last-day games   a game entered on the window's final evening settles a few
                   hours after midnight. Leaving it out removes a little
                   information about one recent bet, which can swap the #10 and
                   #11 wallets and swing a fold either way -- noise, not a leak.
  long-dated bets  a futures position placed weeks earlier settles during the
                   fold being scored. Knowing that outcome is knowing something
                   about the fold itself, especially when the same wallet keeps
                   betting the same team. That is a genuine leak.

Letting the ranking see outcomes settled up to 1, 3, 7 or 30 days late separates
them: if one day of grace restores the old figure, it was last-day games.
"""

import sys

import sweep_common as sc
from sweep_rebalance import run

GRACES = [0, 1, 3, 7, 30]
LAGS = [(0, 1, "< 1 day"), (1, 7, "1-7 days"), (7, 30, "7-30 days"), (30, 10 ** 6, "> 30 days")]


def main():
    con = sc.connect()
    bad = sc.banned(con)
    wins = sc.windows()
    step = wins[1][0] - wins[0][0]

    as_run = run(con, bad, wins, 61, False, None)[0]
    known = {}
    print(f"re-rank on fold boundaries; top {sc.N}, moneyline, {sc.LO:.2f}-{sc.HI:.2f}\n")
    print(sc.header(width=50))
    print(sc.line("sees every outcome (as all sweeps ranked)", as_run, as_run, width=50))
    for g in GRACES:
        known[g] = run(con, bad, wins, 61, True, None, grace=g * sc.DAY)[0]
        name = ("settled by the ranking moment (live)" if g == 0
                else f"settled up to {g} day{'s' if g > 1 else ''} after it")
        print(sc.line(name, known[g], as_run, width=50))

    print("\nPER FOLD -- which wallets the leak moves, and what their late outcomes were")
    lag_agg = {lab: [0, 0.0, 0.0] for _, _, lab in LAGS}
    for i in range(len(wins) - 1):
        t = wins[i + 1][0]
        lo = t - step
        a = sc.ranked(con, lo, t, bad)
        k = sc.ranked(con, lo, t, bad, known_by=t)
        ws = sorted(set(a[:sc.N]) | set(k[:sc.N]))
        q = ",".join("?" * len(ws))
        late = con.execute(
            "SELECT p.wallet w, p.net_pnl pnl, p.capital_at_risk cap, p.resolution_ts rts, m.slug slug "
            "FROM positions p LEFT JOIN markets m ON m.condition_id=p.condition_id "
            "WHERE p.resolved=1 AND p.capital_at_risk>0 AND p.return_per_dollar IS NOT NULL "
            f"  AND p.first_ts>=? AND p.first_ts<? AND p.wallet IN ({q}) "
            "  AND (p.resolution_ts IS NULL OR p.resolution_ts>=?)",
            [lo, t] + ws + [t]).fetchall()
        by_w = {}
        for r in late:
            by_w.setdefault(r["w"], []).append(r)
            if r["w"] in a[:sc.N] and r["rts"] is not None:
                lag = (r["rts"] - t) / sc.DAY
                for l0, l1, lab in LAGS:
                    if l0 <= lag < l1:
                        lag_agg[lab][0] += 1
                        lag_agg[lab][1] += r["cap"]
                        lag_agg[lab][2] += r["pnl"]
                        break
        ra = sc.fold_return(as_run[i])
        rk = sc.fold_return(known[0][i])
        moved = [w for w in ws if (w in a[:sc.N]) != (w in k[:sc.N])]
        print(f"\n  fold {i + 1}: {len(moved) // 2 if len(moved) % 2 == 0 else len(moved) / 2} "
              f"place(s) change; fold return {100 * ra:+.2f}% as ranked, {100 * rk:+.2f}% known-only")
        for w in moved:
            ga = a.index(w) + 1 if w in a else None
            gk = k.index(w) + 1 if w in k else None
            rows = by_w.get(w, [])
            lp = sum(r["pnl"] for r in rows)
            lags = sorted((r["rts"] - t) / sc.DAY for r in rows if r["rts"] is not None)
            med = f"{lags[len(lags) // 2]:.1f}d" if lags else "-"
            big = max(rows, key=lambda r: abs(r["pnl"]), default=None)
            bigs = f"; largest {big['slug']} {big['pnl']:+,.0f}" if big else ""
            side = "dropped" if w in a[:sc.N] else "added  "
            print(f"    {side} {w[:10]}  rank {ga} as ranked -> {gk} known-only;  "
                  f"late outcomes {len(rows)} positions {lp:+,.0f} (median {med} late){bigs}")

    print("\nLATE OUTCOMES among the wallets selected as ranked, all folds")
    print(f"  {'settled after ranking':<22}{'n':>6}{'capital':>14}{'P&L':>14}")
    for _, _, lab in LAGS:
        n, c, p = lag_agg[lab]
        print(f"  {lab:<22}{n:>6,}{c:>14,.0f}{p:>+14,.0f}")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
