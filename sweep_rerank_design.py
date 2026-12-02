"""What the November re-rank should look like: list length and an activity check.

Six weeks live, eight of the ten followed wallets produced nothing the bot could
copy: four placed no bet at all, one placed three, and three trade only markets
the rules refuse (long-dated, or priced outside the band). One Dota wallet took
85% of the stake. Both remedies were tested before, separately -- 15 wallets
(sweep_wallet_count.py) and requiring recent activity (sweep_activity.py) -- but
never together, and never with the activity check defined the way the bot would
actually experience it.

Two definitions of "active in the last 30 days" before each ranking:

  copyable          a moneyline bet in the band, their stake >= $50 -- as tested
                    in sweep_activity.py
  copyable & short  the same, and settling within 7 days -- a bet the live bot
                    would really have copied. A wallet trading only long-dated
                    markets is active by the first definition and silent to the bot

Vacated places are filled from further down the ranking (top 60 scanned).
Everything else is the recommended configuration, six schedule phases, scored per
dollar and in dollars at the bot's sizing.

    python sweep_rerank_design.py
"""

import sys

import sweep_common as sc
from sweep_final import OFFSETS, comp, losing_comps
from sweep_settle_window import iso
from sweep_streak_robust import history, streak
from sweep_wallet_count import MAX_TRADE, SCALE, SLIPPAGE, peak_exposure

LOOKBACK, MAX_DAYS, ACTIVE_DAYS, SCAN = 180, 7, 30, 60
VARIANTS = [
    ("10 wallets, no check (live)", 10, None),
    ("10 wallets, active: copyable", 10, "copyable"),
    ("10 wallets, active: copyable & short", 10, "short"),
    ("15 wallets, no check", 15, None),
    ("15 wallets, active: copyable", 15, "copyable"),
    ("15 wallets, active: copyable & short", 15, "short"),
]


def far(r):
    end = iso(r["end_date"])
    return bool(end and (end - r["ts"]) / 86400.0 > MAX_DAYS)


def main():
    con = sc.connect()
    bad = sc.banned(con)
    wins = sc.windows()
    start = wins[1][0]
    step = wins[1][0] - wins[0][0]
    nf = len(wins) - 1
    results = {v[0]: [] for v in VARIANTS}
    traded = {v[0]: [] for v in VARIANTS}

    for off in OFFSETS:
        folds = {v[0]: [[] for _ in range(nf)] for v in VARIANTS}
        seats = {v[0]: [0, 0] for v in VARIANTS}
        cuts = sc.schedule(wins, 61, off)
        for t, t1 in zip(cuts, cuts[1:]):
            order = sc.ranked(con, t - LOOKBACK * sc.DAY, t, bad, known_by=t)[:SCAN]
            if not order:
                continue
            train = sc.copy_rows(con, order, t - LOOKBACK * sc.DAY, t)
            test = sc.copy_rows(con, order, t, t1)
            recent = [r for r in train if r["ts"] >= t - ACTIVE_DAYS * sc.DAY]
            alive = {"copyable": {r["w"] for r in recent},
                     "short": {r["w"] for r in recent if not far(r)}}
            skip = {(r["w"], r["tok"]) for r in streak(test, history(train + test), 2)[1]}
            for r in test:
                r["far"] = far(r)
            for name, n, check in VARIANTS:
                pool = order if check is None else [w for w in order if w in alive[check]]
                chosen = set(pool[:n])
                losers = losing_comps([r for r in train if r["w"] in chosen], t)
                kept = [r for r in test if r["w"] in chosen and not r["far"]
                        and (r["w"], r["tok"]) not in skip and comp(r) not in losers]
                for r in kept:
                    folds[name][int((r["ts"] - start) // step)].append(r)
                seats[name][0] += len({r["w"] for r in kept})
                seats[name][1] += len(chosen)
        for name, *_ in VARIANTS:
            results[name].append(folds[name])
            if seats[name][1]:
                traded[name].append(seats[name][0] / seats[name][1])

    print(f"{LOOKBACK}-day lookback on settled outcomes, both skip rules, {MAX_DAYS}-day settle window, "
          f"{len(OFFSETS)} phases; activity = a bet in the {ACTIVE_DAYS} days before each ranking")
    print(f"dollars at {100 * SCALE:.0f}% of their stake capped at ${MAX_TRADE:,.0f}, "
          f"slippage {100 * SLIPPAGE:.1f}%, per 61-day fold\n")
    head = (f"{'':40}{'per $':>8}{'worst ph':>10}{'ex-best':>9}{'top wallet':>12}{'traded':>8}"
            f"{'positions':>11}{'staked':>9}{'net':>8}{'worst fold $':>14}{'peak open':>11}")
    print(head)
    print("-" * len(head))
    mean = lambda v: sum(v) / len(v)
    for name, *_ in VARIANTS:
        rets, exb, tops, nets, stakes, pos, peaks, worst = [], [], [], [], [], [], [], []
        for folds in results[name]:
            allr = [r for f in folds for r in f]
            cap = sum(r["cap"] for r in allr)
            rets.append(sum(r["pnl"] for r in allr) / cap)
            stake = net = 0.0
            per_w = {}
            for f in folds:
                fnet = sum(min(SCALE * r["cap"], MAX_TRADE) * ((1 + r["pnl"] / r["cap"]) / (1 + SLIPPAGE) - 1)
                           for r in f)
                worst.append(fnet)
            for r in allr:
                s = min(SCALE * r["cap"], MAX_TRADE)
                stake += s
                net += s * ((1 + r["pnl"] / r["cap"]) / (1 + SLIPPAGE) - 1)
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
        print(f"  {name:38}{100 * mean(rets):>7.2f}%{100 * min(rets):>9.2f}%{100 * mean(exb):>8.2f}%"
              f"{100 * mean(tops):>11.0f}%{mean(traded[name]):>8.0%}{mean(pos):>11,.0f}{mean(stakes):>9,.0f}"
              f"{mean(nets):>+8,.0f}{min(worst):>+14,.0f}{mean(peaks):>11,.0f}")
    print("\ntraded = share of the selected wallets that placed a bet the bot would copy.")
    print("worst fold $ = the worst single 61-day fold in any phase, at bot sizing.")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
