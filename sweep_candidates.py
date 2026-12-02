"""The candidates that survived, re-tested the way a live bot would run them.

Three findings undermined the single-schedule walk-forward every earlier sweep
relied on:

  - ranking on outcomes that had not settled yet inflated the live rule by 2.3
    points, almost all of it from futures settling a month or more later
    (sweep_leak.py);
  - shifting the 61-day re-rank schedule off the fold boundaries did worse in
    all five shifts tried, so the boundary schedule -- on which every setting was
    tuned -- is the best of six draws, not a typical one (sweep_phase.py);
  - the stake-size filter sorted positions by their FINAL size, which grows when
    a wallet tops up a bet that is going its way (sweep_filters_battery.py).

So each candidate is re-run with the ranking restricted to settled outcomes, on
all six schedule phases, with stake size taken from the wallet's first order --
every buy fill within a minute of its first. A candidate earns a place only if
it helps across phases. The phases overlap in time and share most positions, so
they are not six independent tests: agreement across them rules out schedule
luck, nothing more.
"""

import statistics
import sys

import sweep_common as sc
from sweep_filters_battery import breakdown
from sweep_streak_robust import history, streak

OFFSETS = [0, 10, 20, 30, 40, 50]
FIRST_ORDER_S = 60
MIN_SHARE, MIN_N = 0.01, 15


def comp(r):
    return (r["slug"] or "?").split("-")[0]


def first_order(con, cache, r):
    key = (r["w"], r["tok"])
    if key not in cache:
        cache[key] = con.execute(
            "SELECT SUM(size*price) v FROM fills INDEXED BY idx_fills_wallet_ts "
            "WHERE wallet=? AND ts>=? AND ts<=? AND token_id=? AND side='BUY'",
            (r["w"], r["ts"], r["ts"] + FIRST_ORDER_S, r["tok"])).fetchone()["v"]
    return cache[key]


def prepare(con, cache, t, train, test):
    """Everything the candidates decide with, from what existed at time t."""
    for r in train + test:
        r["fo"] = first_order(con, cache, r)
    by = {}
    for r in train:
        by.setdefault(r["w"], []).append(r)
    med_fo, med_cap = {}, {}
    for w, g in by.items():
        fo = [r["fo"] for r in g if r["fo"]]
        med_fo[w] = statistics.median(fo) if fo else None
        med_cap[w] = statistics.median([r["cap"] for r in g])
    table = {}
    for r in train:
        if r["rts"] is not None and r["rts"] < t:
            e = table.setdefault(comp(r), [0.0, 0.0, 0])
            e[0] += r["pnl"]
            e[1] += r["cap"]
            e[2] += 1
    total = sum(v[1] for v in table.values())
    losers = {k for k, (p, c, n) in table.items()
              if total > 0 and p < 0 and c / total >= MIN_SHARE and n >= MIN_N}
    hist = history(train + test)
    for r in test:
        m = med_fo.get(r["w"])
        r["fo_ratio"] = r["fo"] / m if (m and r["fo"]) else None
        r["grew"] = r["cap"] / r["fo"] if r["fo"] else None
    return {"med_fo": med_fo, "med_cap": med_cap, "losers": losers,
            "skip2": {(r["w"], r["tok"]) for r in streak(test, hist, 2)[1]},
            "skip3": {(r["w"], r["tok"]) for r in streak(test, hist, 3)[1]}}


def first_at_least(k):
    def keep(ctx, r):
        m = ctx["med_fo"].get(r["w"])
        return not (m and r["fo"]) or r["fo"] >= k * m
    return keep


def final_at_least(k):
    def keep(ctx, r):
        m = ctx["med_cap"].get(r["w"])
        return not m or r["cap"] >= k * m
    return keep


def no_streak(k):
    return lambda ctx, r: (r["w"], r["tok"]) not in ctx[f"skip{k}"]


def no_losing_comp(ctx, r):
    return comp(r) not in ctx["losers"]


def both(*rules):
    return lambda ctx, r: all(rule(ctx, r) for rule in rules)


CANDIDATES = [
    ("first order >= 0.5x their median", first_at_least(0.5)),
    ("first order >= 1x their median", first_at_least(1.0)),
    ("first order >= 2x their median", first_at_least(2.0)),
    ("first order >= 5x their median", first_at_least(5.0)),
    ("FINAL stake >= 0.5x (not runnable)", final_at_least(0.5)),
    ("FINAL stake >= 5x (not runnable)", final_at_least(5.0)),
    ("skip after 2 straight losses", no_streak(2)),
    ("skip after 3 straight losses", no_streak(3)),
    ("drop competitions they lost on", no_losing_comp),
    ("first >= 0.5x + 2-loss skip", both(first_at_least(0.5), no_streak(2))),
    ("first >= 0.5x + competitions", both(first_at_least(0.5), no_losing_comp)),
    ("2-loss skip + competitions", both(no_streak(2), no_losing_comp)),
    ("all three", both(first_at_least(0.5), no_streak(2), no_losing_comp)),
]


def grew_bucket(r):
    g = r["grew"]
    if g is None:
        return "first order not found"
    if g < 1.05:
        return "no top-ups"
    if g < 2:
        return "grew 1-2x after first order"
    if g < 5:
        return "grew 2-5x"
    return "grew 5x or more"


def fo_bucket(r):
    c = r["fo_ratio"]
    if c is None:
        return "no median / not found"
    if c < 0.5:
        return "< 0.5x their median"
    if c < 1:
        return "0.5-1x"
    if c < 2:
        return "1-2x"
    if c < 5:
        return "2-5x"
    return ">= 5x"


def main():
    con = sc.connect()
    bad = sc.banned(con)
    wins = sc.windows()
    start = wins[1][0]
    step = wins[1][0] - wins[0][0]
    nf = len(wins) - 1
    cache = {}
    phases = []
    for off in OFFSETS:
        base = [[] for _ in range(nf)]
        alts = {name: [[] for _ in range(nf)] for name, _ in CANDIDATES}
        cuts = sc.schedule(wins, 61, off)
        for t, t1 in zip(cuts, cuts[1:]):
            ws = sc.ranked(con, t - step, t, bad, known_by=t)[:sc.N]
            train = sc.copy_rows(con, ws, t - step, t)
            test = sc.copy_rows(con, ws, t, t1)
            ctx = prepare(con, cache, t, train, test)
            for r in test:
                f = int((r["ts"] - start) // step)
                base[f].append(r)
                for name, keep in CANDIDATES:
                    if keep(ctx, r):
                        alts[name][f].append(r)
        phases.append((off, base, alts))

    print(f"ranking on settled outcomes only; top {sc.N}, 61-day lookback, re-rank every 61 days;")
    print(f"moneyline, {sc.LO:.2f}-{sc.HI:.2f}, their stake >= ${sc.MIN_STAKE:.0f}; "
          f"{len(OFFSETS)} schedule phases\n")
    w = 38
    labels = ["boundary"] + [f"+{o}d" for o in OFFSETS[1:]]
    head = (f"{'':<{w}}" + "".join(f"{x:>10}" for x in labels)
            + f"{'mean':>9}{'phases':>8}{'folds':>8}{'capital':>9}")
    print(head)
    print("-" * len(head))
    bases = [sc.summary(b) for _, b, _ in phases]
    print(f"{'live rule, return':<{w}}" + "".join(f"{100 * s['ret']:>9.2f}%" for s in bases)
          + f"{100 * sum(s['ret'] for s in bases) / len(bases):>8.2f}%")
    print(f"{'  change from the live rule:':<{w}}")
    for name, _ in CANDIDATES:
        ch, helped, beaten, total, capshare = [], 0, 0, 0, []
        for (_, _, alts), sb in zip(phases, bases):
            sa = sc.summary(alts[name])
            d = sa["ret"] - sb["ret"]
            ch.append(d)
            helped += d > 0
            for x, y in zip(sa["fold"], sb["fold"]):
                if x is not None and y is not None:
                    total += 1
                    beaten += x > y
            capshare.append(sa["cap"] / sb["cap"])
        print(f"{name:<{w}}" + "".join(f"{100 * d:>+8.2f}pp" for d in ch)
              + f"{100 * sum(ch) / len(ch):>+7.2f}pp{f'{helped}/{len(ch)}':>8}"
              + f"{f'{beaten}/{total}':>8}{100 * sum(capshare) / len(capshare):>8.0f}%")

    _, base0, alts0 = phases[0]
    print("\nboundary schedule, change interval resampling whole wallets:")
    print(sc.header(width=w))
    print(sc.line("live rule", base0, base0, width=w))
    for name, _ in CANDIDATES:
        print(sc.line(name, alts0[name], base0, width=w))

    found = sum(1 for rows in base0 for r in rows if r["fo"])
    n0 = sum(len(rows) for rows in base0)
    print(f"\nfirst order found for {found:,} of {n0:,} copied positions (boundary schedule)\n")
    breakdown("HOW MUCH A POSITION GREW AFTER ITS FIRST ORDER", base0, grew_bucket,
              ["no top-ups", "grew 1-2x after first order", "grew 2-5x", "grew 5x or more",
               "first order not found"])
    breakdown("FIRST ORDER relative to the wallet's median first order in the ranking window",
              base0, fo_bucket,
              ["< 0.5x their median", "0.5-1x", "1-2x", "2-5x", ">= 5x", "no median / not found"])
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
