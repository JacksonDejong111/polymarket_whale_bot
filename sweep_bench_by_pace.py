"""Does the losing-streak bench work for a wallet that bets several times a day?

Live, the bench has skipped 35 settled positions of 0xf3ce7f04 -- a Dota wallet
placing about seven copyable bets a day -- and 22 of them won: copying them would
have added about $534. Two straight losses mean something different at that pace.
For a wallet that bets twice a week, they span days and can mark a strategy that
has stopped working; for one that bets every hour, they are one evening's slate
and say nothing about tomorrow.

This splits what the bench skips by the wallet's pace in its ranking window, on
the recommended configuration: 10 wallets, 180-day lookback on settled outcomes,
competition skip, six schedule phases. Variants decided in advance, not tuned:

  bench as live       skip after 2 straight resolved losses until a win
  no bench            competition skip only
  slate merge         outcomes settling within 12h count as one result; tested
                      before (sweep_streak_robust.py) on the 61-day ranking
  exempt fast         no bench for wallets placing 3+ copyable bets a day

    python sweep_bench_by_pace.py
"""

import sys

import sweep_common as sc
from sweep_final import LIVE_BAND, OFFSETS, WIDE, comp, in_band, losing_comps, phase_stats
from sweep_streak_robust import history, streak

N, LB = 10, 180
FAST = 3.0
PACE_BUCKETS = [("under 1 a day", 0, 1), ("1-3 a day", 1, 3), ("3+ a day", 3, 1e9)]
VARIANTS = ["bench as live", "no bench", "slate merge 12h", f"exempt {FAST:.0f}+/day"]
TARGET = "0xf3ce7f04dde4f8c5aed19a20e5ecd8520e5ca57a"


def main():
    con = sc.connect()
    bad = sc.banned(con)
    wins = sc.windows()
    start = wins[1][0]
    step = wins[1][0] - wins[0][0]
    nf = len(wins) - 1
    per = {v: [] for v in VARIANTS}
    skipped = {b[0]: [] for b in PACE_BUCKETS}
    target_skip, target_kept = [], []

    for off in OFFSETS:
        folds = {v: [[] for _ in range(nf)] for v in VARIANTS}
        cuts = sc.schedule(wins, 61, off)
        for t, t1 in zip(cuts, cuts[1:]):
            ws = sc.ranked(con, t - LB * sc.DAY, t, bad, known_by=t)[:N]
            train = [r for r in sc.copy_rows(con, ws, t - LB * sc.DAY, t, band=WIDE) if in_band(r, LIVE_BAND)]
            test = [r for r in sc.copy_rows(con, ws, t, t1, band=WIDE) if in_band(r, LIVE_BAND)]
            pace = {w: sum(1 for r in train if r["w"] == w) / LB for w in ws}
            losers = losing_comps(train, t)
            test = [r for r in test if comp(r) not in losers]
            live = {(r["w"], r["tok"]) for r in streak(test, history(train + test), 2)[1]}
            merged = {(r["w"], r["tok"]) for r in streak(test, history(train + test, 0, 12 * sc.HOUR), 2)[1]}
            rules = {
                "bench as live": live,
                "no bench": set(),
                "slate merge 12h": merged,
                f"exempt {FAST:.0f}+/day": {k for k in live if pace.get(k[0], 0) < FAST},
            }
            for r in test:
                f = int((r["ts"] - start) // step)
                for v, skip in rules.items():
                    if (r["w"], r["tok"]) not in skip:
                        folds[v][f].append(r)
                if (r["w"], r["tok"]) in live:
                    p = pace.get(r["w"], 0)
                    for name, lo, hi in PACE_BUCKETS:
                        if lo <= p < hi:
                            skipped[name].append(r)
                if r["w"] == TARGET:
                    (target_skip if (r["w"], r["tok"]) in live else target_kept).append(r)
        for v in VARIANTS:
            per[v].append(phase_stats(folds[v]))

    print(f"{N} wallets, {LB}-day lookback on settled outcomes, competition skip on, six phases\n")
    print(f"{'':24}{'mean':>8}{'worst phase':>13}{'ex-best':>9}{'worst fold':>12}{'positions/fold':>16}")
    for v in VARIANTS:
        ps = per[v]
        rets = [p["ret"] for p in ps]
        exb = [p["ex_best"] for p in ps if p["ex_best"] is not None]
        print(f"  {v:22}{100 * sum(rets) / len(rets):>7.2f}%{100 * min(rets):>12.2f}%"
              f"{100 * sum(exb) / len(exb):>8.2f}%{100 * min(p['worst_fold'] for p in ps):>11.2f}%"
              f"{sum(p['n'] for p in ps) / len(ps):>16,.0f}")

    def line(name, rows):
        cap = sum(r["cap"] for r in rows)
        pnl = sum(r["pnl"] for r in rows)
        won = sum(1 for r in rows if r["pnl"] > 0)
        if not rows:
            print(f"  {name:22} none")
            return
        print(f"  {name:22} {len(rows):6,d} positions  won {100 * won / len(rows):5.1f}%  "
              f"return {100 * pnl / cap:+7.2f}% per dollar")

    print("\nWHAT THE LIVE BENCH SKIPS, by the wallet's pace in its ranking window")
    print("(positive = the skipped bets made money, so skipping them cost; summed over six phases)")
    for name, *_ in PACE_BUCKETS:
        line(name, skipped[name])
    print(f"\n{TARGET[:10]} ALONE, every phase it was selected")
    line("skipped by the bench", target_skip)
    line("copied", target_kept)
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
