"""Does the high-conviction filter survive at the bot's own sizing?

sweep_candidates.py found that copying only a wallet's high-conviction bets -- its first order at
least k times its median first order in the ranking window -- added +6.26pp at k=5 in all six
phases, measured on the wallets' own capital. At the bot's sizing (3% of their stake, capped per
trade) the cap flattens their largest bets, so the copied book tilts toward their small ones, and
the filter drops exactly those. This replays the recommended configuration at bot sizing, in dollars
per 61 days, after the 4.3% slippage measured live, with and without the filter.

Same machinery as sweep_bot_scale.py (ranking on settled outcomes, both skip rules, six phases).
The settle window follows the LIVE bot (skip only when the scheduled end is known and > 7 days out).
The conviction test follows sweep_candidates.first_at_least (a row with no first order or no median
is kept). Read-only. Optional argument: number of schedule phases to run (default all six).
"""
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sweep_common as sc
from sweep_final import OFFSETS, comp, losing_comps
from sweep_streak_robust import history, streak
from sweep_candidates import first_order
from sweep_settle_window import iso

N, SCALE, SLIPPAGE, LB, SETTLE_DAYS = 10, 0.03, 0.043, 180, 7
CONFIGS = [  # name, cap per trade, conviction multiple (None = off), settle window on
    ("recommended, $500 cap (doc's row)", 500, None, False),
    ("recommended, $1,000 cap", 1000, None, False),
    ("+ 7-day settle window = LIVE BOT", 1000, None, True),
    ("live + first order >= 1x median", 1000, 1.0, True),
    ("live + first order >= 2x median", 1000, 2.0, True),
    ("live + first order >= 5x median", 1000, 5.0, True),
    ("live + >= 5x median, $500 cap", 500, 5.0, True),
]
BASE = 2   # the live-equivalent row, for the head-to-head count


def bot(rows, cap):
    stake = gross = net = 0.0
    capped = 0
    for r in rows:
        s = min(SCALE * r["cap"], cap)
        ret = r["pnl"] / r["cap"]
        stake += s
        gross += s * ret
        net += s * ((1 + ret) / (1 + SLIPPAGE) - 1)
        capped += SCALE * r["cap"] > cap
    return stake, gross, net, capped


def main():
    offsets = OFFSETS[:int(sys.argv[1])] if len(sys.argv) > 1 else OFFSETS
    con = sc.connect()
    bad = sc.banned(con)
    wins = sc.windows()
    start = wins[1][0]
    step = wins[1][0] - wins[0][0]
    nf = len(wins) - 1
    cache, t0 = {}, time.time()
    res = {i: [] for i in range(len(CONFIGS))}
    for off in offsets:
        folds = {i: [[] for _ in range(nf)] for i in range(len(CONFIGS))}
        cuts = sc.schedule(wins, 61, off)
        for t, t1 in zip(cuts, cuts[1:]):
            ws = sc.ranked(con, t - LB * sc.DAY, t, bad, known_by=t)[:N]
            train = sc.copy_rows(con, ws, t - LB * sc.DAY, t)
            test = sc.copy_rows(con, ws, t, t1)
            skip = {(r["w"], r["tok"]) for r in streak(test, history(train + test), 2)[1]}
            losers = losing_comps(train, t)
            test = [r for r in test if (r["w"], r["tok"]) not in skip and comp(r) not in losers]
            for r in train + test:
                r["fo"] = first_order(con, cache, r)
            by = {}
            for r in train:
                if r["fo"]:
                    by.setdefault(r["w"], []).append(r["fo"])
            med = {w: statistics.median(v) for w, v in by.items()}
            for r in test:
                end = iso(r["end_date"])
                r["to_end"] = (end - r["ts"]) / 86400.0 if end else None
            for i, (_, cap, k, settle) in enumerate(CONFIGS):
                for r in test:
                    if settle and r["to_end"] is not None and r["to_end"] > SETTLE_DAYS:
                        continue
                    if k is not None:
                        m = med.get(r["w"])
                        if m and r["fo"] and r["fo"] < k * m:
                            continue
                    folds[i][int((r["ts"] - start) // step)].append(r)
        for i, (_, cap, _, _) in enumerate(CONFIGS):
            per = [bot(rows, cap) for rows in folds[i]]
            s = sum(x[0] for x in per)
            summ = sc.summary(folds[i])
            res[i].append({"their": summ["ret"] if summ else 0.0,
                           "bot": (sum(x[1] for x in per) / s) if s else 0.0,
                           "staked": s / nf, "gross": sum(x[1] for x in per) / nf,
                           "net": sum(x[2] for x in per) / nf, "worst_fold": min(x[2] for x in per),
                           "capped": sum(x[3] for x in per), "n": sum(len(rows) for rows in folds[i])})
        print(f"  phase offset {off:>2} done  ({time.time() - t0:>5.0f}s, {len(cache):,} first orders looked up)",
              flush=True)

    avg = lambda v: sum(v) / len(v)
    print(f"\nBOT SIZING: {100 * SCALE:.0f}% of their stake, capped per trade; slippage {100 * SLIPPAGE:.1f}%; "
          f"{N} wallets, {LB}-day ranking on settled outcomes, both skip rules; {len(offsets)} schedule phase(s); "
          f"dollars per 61 days\n")
    w = 36
    head = (f"{'':<{w}}{'their $':>9}{'bot ret':>9}{'staked':>9}{'gross':>9}{'NET':>9}{'worst phase':>13}"
            f"{'worst 61d':>11}{'capped':>8}{'pos/fold':>9}{'beats live':>12}")
    print(head)
    print("-" * len(head))
    base_net = [p["net"] for p in res[BASE]]
    for i, (name, *_ ) in enumerate(CONFIGS):
        ps = res[i]
        beats = sum(1 for a, b in zip([p["net"] for p in ps], base_net) if a > b)
        print(f"{name:<{w}}{100 * avg([p['their'] for p in ps]):>8.2f}%{100 * avg([p['bot'] for p in ps]):>8.2f}%"
              f"{avg([p['staked'] for p in ps]):>9,.0f}{avg([p['gross'] for p in ps]):>+9,.0f}"
              f"{avg([p['net'] for p in ps]):>+9,.0f}{min(p['net'] for p in ps):>+13,.0f}"
              f"{min(p['worst_fold'] for p in ps):>+11,.0f}"
              f"{100 * sum(p['capped'] for p in ps) / max(1, sum(p['n'] for p in ps)):>7.0f}%"
              f"{avg([p['n'] for p in ps]) / nf:>9,.0f}"
              f"{'' if i == BASE else f'{beats}/{len(ps)}':>12}")
    print("\nNET per 61-day fold, by schedule phase:")
    for i, (name, *_ ) in enumerate(CONFIGS):
        print(f"  {name:<{w}}" + "".join(f"{p['net']:>+9,.0f}" for p in res[i]))
    con.close()


if __name__ == "__main__":
    main()
