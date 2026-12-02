"""Is the live configuration still the right one once schedule luck is removed?

Ten wallets, a 61-day lookback and the 0.30-0.90 band were all chosen on the
fold-boundary schedule, which sweep_phase.py showed is the best of six phases.
Settings tuned on one lucky draw look better than they are, and settings that
lost on it may have lost to luck. This re-runs the structural choices on all six
phases with the ranking restricted to settled outcomes, and reports each by its
mean across phases, its worst phase, and how many phases made money.

Lookbacks longer than 61 days cannot reach before the data starts, so the first
stretch of the first fold ranks on 61 days whatever the setting.
"""

import sys

import sweep_common as sc

OFFSETS = [0, 10, 20, 30, 40, 50]
NS = [3, 5, 10, 15, 20, 30]
LOOKBACKS = [30, 61, 120, 180]
BANDS = [(0.30, 0.90), (0.20, 0.90), (0.30, 0.95), (0.40, 0.90), (0.50, 0.90), (0.05, 0.95)]
WIDE = (0.0, 1.0)


def cell(phase_folds):
    rets = [sc.summary(f)["ret"] for f in phase_folds]
    mean = sum(rets) / len(rets)
    return mean, min(rets), sum(1 for x in rets if x > 0), len(rets)


def fmt(c):
    mean, worst, pos, n = c
    return f"{100 * mean:+.1f}% ({100 * worst:+.1f}%, {pos}/{n})"


def main():
    con = sc.connect()
    bad = sc.banned(con)
    wins = sc.windows()
    start = wins[1][0]
    step = wins[1][0] - wins[0][0]
    nf = len(wins) - 1
    res = {}
    for lb in LOOKBACKS:
        for off in OFFSETS:
            folds = {(n, b): [[] for _ in range(nf)] for n in NS for b in BANDS}
            cuts = sc.schedule(wins, 61, off)
            for t, t1 in zip(cuts, cuts[1:]):
                order = sc.ranked(con, t - lb * sc.DAY, t, bad, known_by=t)[:max(NS)]
                rank = {w: i for i, w in enumerate(order)}
                for r in sc.copy_rows(con, order, t, t1, band=WIDE):
                    f = int((r["ts"] - start) // step)
                    for n in NS:
                        if rank[r["w"]] >= n:
                            continue
                        for b in BANDS:
                            if b[0] <= r["ep"] <= b[1]:
                                folds[(n, b)][f].append(r)
            for key, v in folds.items():
                res.setdefault((lb,) + key, []).append(v)

    live_band = BANDS[0]
    print(f"ranking on settled outcomes only; re-rank every 61 days on {len(OFFSETS)} schedule "
          f"phases; moneyline, their stake >= ${sc.MIN_STAKE:.0f}")
    print("each cell: mean return across phases (worst phase, phases that made money)\n")

    print(f"WALLETS x LOOKBACK, band {live_band[0]:.2f}-{live_band[1]:.2f}")
    print(f"  {'wallets':<9}" + "".join(f"{str(lb) + ' days':>26}" for lb in LOOKBACKS))
    for n in NS:
        cells = "".join(f"{fmt(cell(res[(lb, n, live_band)])):>26}" for lb in LOOKBACKS)
        print(f"  {n:<9}{cells}{'   <- live' if n == sc.N else ''}")

    print("\nBAND x WALLETS, 61-day lookback")
    print(f"  {'band':<11}" + "".join(f"{str(n) + ' wallets':>26}" for n in NS))
    for b in BANDS:
        cells = "".join(f"{fmt(cell(res[(61, n, b)])):>26}" for n in NS)
        tag = "   <- live" if b == live_band else ""
        print(f"  {f'{b[0]:.2f}-{b[1]:.2f}':<11}{cells}{tag}")

    print("\nThe live setting is 10 wallets, 61 days, 0.30-0.90. Differences of a point or two between")
    print("neighbouring cells are inside the spread across phases and should not be read as a ranking.")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
