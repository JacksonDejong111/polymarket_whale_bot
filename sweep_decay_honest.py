"""When a followed wallet stops working, what do you do about it?

Cutting a wallet that has gone cold is the obvious move, and every version of it
this project has tested has lost money. So the question deserves its own answer
rather than an instinct, on the honest basis: ranking on settled outcomes only,
ten wallets, a 180-day lookback, both skip rules, six schedule phases.

  DECAY     how the selected ten do in the 61 days after they are picked, and in
            each 61 days after that. If the EDGE dies quickly, replacement has to
            be quick. If what dies is their ACTIVITY, the problem is a roster
            going quiet, not a roster going bad -- a different fix entirely.
  TURNOVER  how much of the top ten is still the top ten two, four and six months
            later. This is how much churn a scheduled re-rank actually causes,
            and therefore how much of the list a "replace the losers" rule would
            be churning on top of it.
  POLICY    re-rank never, every 122 days, 61, 30 or 14 -- the freeze-versus-
            refresh question answered end to end, in the only units that matter.

Everything is measured on positions the bot would actually copy.
"""

import sys

import sweep_common as sc
from sweep_final import OFFSETS, comp, losing_comps, phase_stats
from sweep_streak_robust import history, streak

N = 10
LOOKBACK = 180
STEPS = 4
POLICIES = [("never re-rank", 10 ** 4), ("every 122 days", 122), ("every 61 days (live)", 61),
            ("every 30 days", 30), ("every 14 days", 14)]


def pick(con, bad, t):
    return sc.ranked(con, t - LOOKBACK * sc.DAY, t, bad, known_by=t)[:N]


def decay_and_turnover(con, bad, wins):
    step = wins[1][0] - wins[0][0]
    end = wins[-1][1]
    by_k = {k: {"pnl": 0.0, "cap": 0.0, "n": 0, "moments": 0, "active": 0, "seats": 0}
            for k in range(STEPS)}
    kept = {k: [] for k in (1, 2, 3)}
    for off in OFFSETS:
        cuts = sc.schedule(wins, 61, off)
        for t in cuts[:-1]:
            ws = pick(con, bad, t)
            if not ws:
                continue
            for k in range(STEPS):
                a, b = t + k * step, t + (k + 1) * step
                if b > end:
                    break
                rows = sc.copy_rows(con, ws, a, b)
                d = by_k[k]
                d["pnl"] += sum(r["pnl"] for r in rows)
                d["cap"] += sum(r["cap"] for r in rows)
                d["n"] += len(rows)
                d["moments"] += 1
                d["active"] += len({r["w"] for r in rows})
                d["seats"] += len(ws)
            for k in kept:
                t2 = t + k * step
                if t2 >= end:
                    continue
                later = pick(con, bad, t2)
                if later:
                    kept[k].append(len(set(ws) & set(later)))

    print("DECAY -- the same ten wallets, window by window after they were picked")
    print(f"  {'window after picking':<24}{'return':>9}{'positions':>11}"
          f"{'still trading':>15}{'rankings':>10}")
    for k in range(STEPS):
        d = by_k[k]
        if not d["moments"]:
            continue
        print(f"  {('the next 61 days' if k == 0 else f'{k + 1} windows later'):<24}"
              f"{100 * d['pnl'] / d['cap']:>8.2f}%{d['n'] / d['moments']:>11,.0f}"
              f"{d['active'] / d['seats']:>14.0%}{d['moments']:>10}")
    print()

    print("TURNOVER -- how many of the ten are still in the top ten later")
    for k, v in kept.items():
        if v:
            print(f"  after {k * 61:>3} days: {sum(v) / len(v):.1f} of 10 survive "
                  f"({len(v)} rankings compared)")
    print()


def policy(con, bad, wins, every):
    start = wins[1][0]
    step = wins[1][0] - wins[0][0]
    nf = len(wins) - 1
    per = []
    for off in OFFSETS:
        folds = [[] for _ in range(nf)]
        cuts = sc.schedule(wins, every, off) if every < 1000 else [start, wins[-1][1]]
        for t, t1 in zip(cuts, cuts[1:]):
            ws = pick(con, bad, t)
            if not ws:
                continue
            train = sc.copy_rows(con, ws, t - LOOKBACK * sc.DAY, t)
            test = sc.copy_rows(con, ws, t, t1)
            skip = {(r["w"], r["tok"]) for r in streak(test, history(train + test), 2)[1]}
            losers = losing_comps(train, t)
            for r in test:
                if (r["w"], r["tok"]) in skip or comp(r) in losers:
                    continue
                folds[int((r["ts"] - start) // step)].append(r)
        per.append(phase_stats(folds))
    return per


def main():
    con = sc.connect()
    bad = sc.banned(con)
    wins = sc.windows()
    print(f"ten wallets, {LOOKBACK}-day lookback on settled outcomes, both skip rules, "
          f"{len(OFFSETS)} schedule phases\n")
    decay_and_turnover(con, bad, wins)

    print("POLICY -- how often to rebuild the list")
    head = (f"  {'':<24}{'mean':>8}{'worst phase':>13}{'phases+':>9}{'ex-best':>9}"
            f"{'worst fold':>12}{'positions/fold':>16}")
    print(head)
    print("  " + "-" * (len(head) - 2))
    for name, every in POLICIES:
        per = policy(con, bad, wins, every)
        rets = [p["ret"] for p in per]
        exb = [p["ex_best"] for p in per if p["ex_best"] is not None]
        print(f"  {name:<24}{100 * sum(rets) / len(rets):>7.2f}%{100 * min(rets):>12.2f}%"
              f"{f'{sum(1 for x in rets if x > 0)}/{len(rets)}':>9}"
              f"{100 * sum(exb) / len(exb):>8.2f}%"
              f"{100 * min(p['worst_fold'] for p in per):>11.2f}%"
              f"{sum(p['n'] for p in per) / len(per):>16,.0f}")
    print("\n'never re-rank' picks once at the start of the test period and rides it to the end,")
    print("which is the closest this data gets to leaving a list alone for half a year.")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
