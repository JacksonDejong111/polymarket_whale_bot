"""How many wallets should the bot follow?

Ten was chosen early, on the fold-boundary schedule with the leaky ranking, and
every test since has held it fixed. The structural sweep later found return per
dollar falling steadily as the list grows -- but return per dollar is not what is
being maximised. A longer list trades more often, and a bankroll only an eighth
deployed can afford the volume. What matters is dollars earned, and whether the
bankroll can carry the exposure.

So each list length is scored three ways:

  per dollar    what the research measures, and what STRATEGY.md quotes
  in dollars    at the bot's own sizing: 3% of their stake capped at $1,000,
                minus the 4.7% share shortfall the live ledger has measured
  concentration the return with each fold's best wallet removed, the largest
                wallet's share of capital, and the peak capital open at once --
                which is what decides whether a $10,000 bankroll can carry it

Everything else is the recommended configuration: a 180-day lookback on settled
outcomes, the losing-streak bench, the competition skip and the seven-day settle
window, across six schedule phases.

The ranking is computed once per moment and sliced, so every list length sees
exactly the same wallets in the same order -- the only thing that changes is how
far down the list the bot goes.
"""

import sys

import sweep_common as sc
from sweep_final import OFFSETS, comp, losing_comps
from sweep_settle_window import iso
from sweep_streak_robust import history, streak

COUNTS = [3, 5, 10, 15, 20, 25, 30, 40]
LOOKBACK = 180
MAX_DAYS = 7
SCALE = 0.03
MAX_TRADE = 1000.0
SLIPPAGE = 0.047


def peak_exposure(rows):
    """Most bot-scale capital open at any one moment: the bankroll it needs."""
    events = []
    for r in rows:
        s = min(SCALE * r["cap"], MAX_TRADE)
        end = r["rts"] or (r["ts"] + 86400)
        events.append((r["ts"], s))
        events.append((max(end, r["ts"] + 1), -s))
    events.sort()
    cur = peak = 0.0
    for _, d in events:
        cur += d
        peak = max(peak, cur)
    return peak


def main():
    con = sc.connect()
    bad = sc.banned(con)
    wins = sc.windows()
    start = wins[1][0]
    step = wins[1][0] - wins[0][0]
    nf = len(wins) - 1
    top = max(COUNTS)

    # results[n][phase] = list of folds
    results = {n: [] for n in COUNTS}
    active = {n: [] for n in COUNTS}
    for off in OFFSETS:
        folds = {n: [[] for _ in range(nf)] for n in COUNTS}
        seats = {n: [0, 0] for n in COUNTS}
        cuts = sc.schedule(wins, 61, off)
        for t, t1 in zip(cuts, cuts[1:]):
            order = sc.ranked(con, t - LOOKBACK * sc.DAY, t, bad, known_by=t)[:top]
            if not order:
                continue
            rank = {w: i for i, w in enumerate(order)}
            train = sc.copy_rows(con, order, t - LOOKBACK * sc.DAY, t)
            test = sc.copy_rows(con, order, t, t1)
            # A wallet's own record decides the bench, so the skipped set is the
            # same however long the list is.
            skip = {(r["w"], r["tok"]) for r in streak(test, history(train + test), 2)[1]}
            for r in test:
                end = iso(r["end_date"])
                r["far"] = bool(end and (end - r["ts"]) / 86400.0 > MAX_DAYS)
            for n in COUNTS:
                sub_train = [r for r in train if rank[r["w"]] < n]
                losers = losing_comps(sub_train, t)
                kept = [r for r in test
                        if rank[r["w"]] < n and not r["far"]
                        and (r["w"], r["tok"]) not in skip and comp(r) not in losers]
                for r in kept:
                    folds[n][int((r["ts"] - start) // step)].append(r)
                seats[n][0] += len({r["w"] for r in kept})
                seats[n][1] += min(n, len(order))
        for n in COUNTS:
            results[n].append(folds[n])
            if seats[n][1]:
                active[n].append(seats[n][0] / seats[n][1])

    print(f"{LOOKBACK}-day lookback on settled outcomes, both skip rules, {MAX_DAYS}-day settle "
          f"window, {len(OFFSETS)} schedule phases")
    print(f"dollars at {100 * SCALE:.0f}% of their stake capped at ${MAX_TRADE:,.0f}, "
          f"slippage {100 * SLIPPAGE:.1f}%, per 61-day fold\n")
    head = (f"{'wallets':>8}{'per $':>9}{'worst phase':>13}{'ex-best':>9}{'top wallet':>12}"
            f"{'traded':>8}{'positions':>11}{'staked':>10}{'net':>9}{'peak open':>11}")
    print(head)
    print("-" * len(head))
    for n in COUNTS:
        rets, exb, tops, nets, stakes, pos, peaks = [], [], [], [], [], [], []
        for folds in results[n]:
            allr = [r for f in folds for r in f]
            cap = sum(r["cap"] for r in allr)
            rets.append(sum(r["pnl"] for r in allr) / cap)
            stake = gross = net = 0.0
            per_w = {}
            for r in allr:
                s = min(SCALE * r["cap"], MAX_TRADE)
                ret = r["pnl"] / r["cap"]
                stake += s
                gross += s * ret
                net += s * ((1 + ret) / (1 + SLIPPAGE) - 1)
                per_w[r["w"]] = per_w.get(r["w"], 0.0) + r["cap"]
            stakes.append(stake / len(folds))
            nets.append(net / len(folds))
            pos.append(len(allr) / len(folds))
            tops.append(max(per_w.values()) / cap if per_w else 0.0)
            peaks.append(peak_exposure(allr))
            p = c = 0.0
            for f in folds:
                by = {}
                for r in f:
                    d = by.setdefault(r["w"], [0.0, 0.0])
                    d[0] += r["pnl"]
                    d[1] += r["cap"]
                if not by:
                    continue
                best = max(by, key=lambda w: by[w][0])
                p += sum(v[0] for v in by.values()) - by[best][0]
                c += sum(v[1] for v in by.values()) - by[best][1]
            exb.append(p / c if c else 0.0)
        mean = lambda v: sum(v) / len(v)
        print(f"{n:>8}{100 * mean(rets):>8.2f}%{100 * min(rets):>12.2f}%"
              f"{100 * mean(exb):>8.2f}%{100 * mean(tops):>11.0f}%"
              f"{mean(active[n]):>7.0%}{mean(pos):>11,.0f}{mean(stakes):>10,.0f}"
              f"{mean(nets):>+9,.0f}{mean(peaks):>11,.0f}")
    print("\ntraded = share of the selected wallets that placed a copyable bet at all.")
    print("peak open = most bot-scale capital open at one moment, against a $10,000 bankroll.")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
