"""The best combination found, on the structures that tested best, with its risks.

sweep_robust_config.py showed two structural changes that held in every one of
six schedule phases once the ranking used settled outcomes only: a longer ranking
lookback, and fewer wallets. Both were monotone -- every step longer, or fewer,
did better -- which is the shape of an effect rather than a lucky cell.
sweep_candidates.py showed two trade rules helping in at least five of six
phases: skipping a wallet after two straight resolved losses until it wins again,
and skipping competitions the selected wallets lost money on in the ranking
window. Together they helped in all six.

This puts them together and asks what each structure costs in concentration.
Fewer wallets earning more per dollar can simply mean one wallet carrying the
book, so every row also reports the return with each fold's best wallet removed,
the largest wallet's average share of copied capital, and the worst single fold
in any phase.

All rows: ranking on settled outcomes only, re-rank every 61 days, six schedule
phases, moneyline, their stake >= $50. History for both rules is measured on the
0.30-0.90 band whichever band is copied.
"""

import sys

import sweep_common as sc
from sweep_streak_robust import history, streak

OFFSETS = [0, 10, 20, 30, 40, 50]
MIN_SHARE, MIN_N = 0.01, 15
WIDE = (0.0, 1.0)
LIVE_BAND = (0.30, 0.90)

STRUCTURES = [
    ("10 wallets, 61-day lookback (live)", 10, 61),
    ("10 wallets, 120-day lookback", 10, 120),
    ("10 wallets, 180-day lookback", 10, 180),
    ("5 wallets, 120-day lookback", 5, 120),
    ("5 wallets, 180-day lookback", 5, 180),
    ("3 wallets, 180-day lookback", 3, 180),
]
RULES = [
    ("copy everything", False, False, LIVE_BAND),
    ("skip after 2 straight losses", True, False, LIVE_BAND),
    ("skip competitions they lost on", False, True, LIVE_BAND),
    ("both rules", True, True, LIVE_BAND),
    ("both rules, band 0.50-0.90", True, True, (0.50, 0.90)),
]


def comp(r):
    return (r["slug"] or "?").split("-")[0]


def in_band(r, band):
    return band[0] <= r["ep"] <= band[1]


def losing_comps(train, t):
    table = {}
    for r in train:
        if r["rts"] is not None and r["rts"] < t:
            e = table.setdefault(comp(r), [0.0, 0.0, 0])
            e[0] += r["pnl"]
            e[1] += r["cap"]
            e[2] += 1
    total = sum(v[1] for v in table.values())
    return {k for k, (p, c, n) in table.items()
            if total > 0 and p < 0 and c / total >= MIN_SHARE and n >= MIN_N}


def phase_stats(folds):
    s = sc.summary(folds)
    p_ex = c_ex = 0.0
    shares = []
    for rows in folds:
        per = {}
        for r in rows:
            d = per.setdefault(r["w"], [0.0, 0.0])
            d[0] += r["pnl"]
            d[1] += r["cap"]
        if not per:
            continue
        cap = sum(v[1] for v in per.values())
        best = max(per, key=lambda w: per[w][0])
        p_ex += sum(v[0] for v in per.values()) - per[best][0]
        c_ex += cap - per[best][1]
        shares.append(max(v[1] for v in per.values()) / cap)
    return {"ret": s["ret"], "worst_fold": s["worst"], "ex_best": p_ex / c_ex if c_ex > 0 else None,
            "top_share": sum(shares) / len(shares), "n": s["n"] / len(folds), "cap": s["cap"]}


def main():
    con = sc.connect()
    bad = sc.banned(con)
    wins = sc.windows()
    start = wins[1][0]
    step = wins[1][0] - wins[0][0]
    nf = len(wins) - 1

    print("ranking on settled outcomes only; re-rank every 61 days; 6 schedule phases; moneyline, "
          f"their stake >= ${sc.MIN_STAKE:.0f}")
    print("mean = mean return across phases; ex-best = with each fold's best wallet removed; "
          "top wallet = its average share of capital\n")
    w = 36
    head = (f"{'':<{w}}{'mean':>8}{'worst phase':>13}{'phases+':>9}{'ex-best':>9}"
            f"{'worst fold':>12}{'top wallet':>12}{'positions/fold':>16}{'capital':>9}")

    for sname, n, lb in STRUCTURES:
        per_rule = {name: [] for name, *_ in RULES}
        for off in OFFSETS:
            folds = {name: [[] for _ in range(nf)] for name, *_ in RULES}
            cuts = sc.schedule(wins, 61, off)
            for t, t1 in zip(cuts, cuts[1:]):
                ws = sc.ranked(con, t - lb * sc.DAY, t, bad, known_by=t)[:n]
                train = [r for r in sc.copy_rows(con, ws, t - lb * sc.DAY, t, band=WIDE)
                         if in_band(r, LIVE_BAND)]
                test_all = sc.copy_rows(con, ws, t, t1, band=WIDE)
                test = [r for r in test_all if in_band(r, LIVE_BAND)]
                skip = {(r["w"], r["tok"]) for r in streak(test, history(train + test), 2)[1]}
                losers = losing_comps(train, t)
                for r in test_all:
                    f = int((r["ts"] - start) // step)
                    for name, use_streak, use_comp, band in RULES:
                        if not in_band(r, band):
                            continue
                        if use_streak and (r["w"], r["tok"]) in skip:
                            continue
                        if use_comp and comp(r) in losers:
                            continue
                        folds[name][f].append(r)
            for name in per_rule:
                per_rule[name].append(phase_stats(folds[name]))

        print(sname.upper())
        print(head)
        print("-" * len(head))
        base_cap = sum(p["cap"] for p in per_rule[RULES[0][0]])
        for name, *_ in RULES:
            ps = per_rule[name]
            rets = [p["ret"] for p in ps]
            exb = [p["ex_best"] for p in ps if p["ex_best"] is not None]
            print(f"  {name:<{w - 2}}{100 * sum(rets) / len(rets):>7.2f}%{100 * min(rets):>12.2f}%"
                  f"{f'{sum(1 for x in rets if x > 0)}/{len(rets)}':>9}"
                  f"{100 * sum(exb) / len(exb):>8.2f}%{100 * min(p['worst_fold'] for p in ps):>11.2f}%"
                  f"{100 * sum(p['top_share'] for p in ps) / len(ps):>11.0f}%"
                  f"{sum(p['n'] for p in ps) / len(ps):>16,.0f}"
                  f"{100 * sum(p['cap'] for p in ps) / base_cap:>8.0f}%")
        print()

    print("Reading: a structure is only better if its ex-best return holds up too. When removing one")
    print("wallet per fold collapses the return, the extra return is that wallet, not the structure.")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
