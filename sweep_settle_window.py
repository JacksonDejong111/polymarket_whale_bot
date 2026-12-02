"""How long should a copied bet take to settle?

Every figure in this project measures return per DOLLAR, so a bet that returns
10% in three hours and one that returns 10% in three months count the same. They
are not the same. The second holds the bankroll for a hundred days, and the live
bot's open book is already dominated by politics and crypto markets that settle
in December.

Holding period is only known afterwards, so it cannot be a filter. The market's
scheduled end can: it arrives with the fill. This caps it -- copy only what is
scheduled to settle within N days -- on the recommended configuration (ten
wallets, 180-day lookback on settled outcomes, both skip rules) across six
re-ranking schedules.

Two measures, because they answer different questions:

  per dollar      what every earlier sweep measured, and what the fold returns
                  in STRATEGY.md mean
  per dollar-day  the same P&L over the capital-time it occupied. A bankroll can
                  only be in so many places at once, and this is the number that
                  decides how much a year of it earns

Capital-time is measured to settlement. A wallet that sells out early frees the
money sooner, so the long buckets are, if anything, flattered here.
"""

import datetime as dt
import statistics
import sys

import sweep_common as sc
from sweep_final import OFFSETS, comp, losing_comps, phase_stats
from sweep_streak_robust import history, streak

N = 10
LOOKBACK = 180
CAPS = [1, 3, 7, 30, None]
BUCKETS = [(0, 1, "same day"), (1, 3, "1-3 days"), (3, 7, "3-7 days"),
           (7, 30, "1-4 weeks"), (30, 90, "1-3 months"), (90, 10 ** 6, "over 3 months")]


def iso(s):
    if not s:
        return None
    t = str(s).strip().replace("Z", "+00:00")
    if " " in t and "T" not in t:
        t = t.replace(" ", "T", 1)
    if t.endswith("+00"):
        t += ":00"
    try:
        d = dt.datetime.fromisoformat(t)
    except ValueError:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return d.timestamp()


def bucket(r):
    d = r.get("to_end")
    if d is None:
        return "no end date"
    for lo, hi, lab in BUCKETS:
        if lo <= d < hi:
            return lab
    return "over 3 months"


def collect(con, bad, wins):
    start = wins[1][0]
    step = wins[1][0] - wins[0][0]
    nf = len(wins) - 1
    phases = []
    for off in OFFSETS:
        folds = [[] for _ in range(nf)]
        cuts = sc.schedule(wins, 61, off)
        for t, t1 in zip(cuts, cuts[1:]):
            ws = sc.ranked(con, t - LOOKBACK * sc.DAY, t, bad, known_by=t)[:N]
            train = sc.copy_rows(con, ws, t - LOOKBACK * sc.DAY, t)
            test = sc.copy_rows(con, ws, t, t1)
            skip = {(r["w"], r["tok"]) for r in streak(test, history(train + test), 2)[1]}
            losers = losing_comps(train, t)
            for r in test:
                if (r["w"], r["tok"]) in skip or comp(r) in losers:
                    continue
                end = iso(r["end_date"])
                r["to_end"] = (end - r["ts"]) / 86400.0 if end else None
                held = ((r["rts"] - r["ts"]) / 86400.0) if r["rts"] else r["to_end"]
                r["held"] = max(held or 0.0, 1 / 24.0)      # an hour, minimum
                r["ret"] = r["pnl"] / r["cap"]
                folds[int((r["ts"] - start) // step)].append(r)
        phases.append(folds)
    return phases


def main():
    con = sc.connect()
    bad = sc.banned(con)
    wins = sc.windows()
    phases = collect(con, bad, wins)
    rows = [r for folds in phases[0] for r in folds]

    print(f"ten wallets, 180-day lookback, both skip rules, {len(OFFSETS)} schedule phases")
    print("capital-time is measured to settlement; an early exit frees it sooner\n")

    print("WHAT THE BOOK IS MADE OF, by scheduled time to settle (boundary schedule)")
    head = (f"  {'scheduled':<16}{'n':>6}{'capital':>12}{'% cap':>8}{'per $':>9}"
            f"{'median days held':>19}{'per $ per day':>15}{'a year of that':>16}")
    print(head)
    total = sum(r["cap"] for r in rows)
    order = [b for _, _, b in BUCKETS] + ["no end date"]
    for b in order:
        g = [r for r in rows if bucket(r) == b]
        if not g:
            continue
        cap = sum(r["cap"] for r in g)
        pnl = sum(r["pnl"] for r in g)
        capdays = sum(r["cap"] * r["held"] for r in g)
        rate = pnl / capdays if capdays else 0.0
        print(f"  {b:<16}{len(g):>6}{cap:>12,.0f}{100 * cap / total:>7.1f}%"
              f"{100 * pnl / cap:>8.2f}%{statistics.median([r['held'] for r in g]):>18.2f}d"
              f"{100 * rate:>14.3f}%{100 * rate * 365:>15.0f}%")
    print()

    print("CAPPING IT: copy only what is scheduled to settle within N days")
    head = (f"  {'rule':<22}{'mean':>8}{'worst phase':>13}{'phases+':>9}{'ex-best':>9}"
            f"{'per $ per day':>15}{'positions/fold':>16}{'capital':>9}")
    print(head)
    print("  " + "-" * (len(head) - 2))
    base_cap = None
    for cap in CAPS:
        per, capdays, pnl_sum = [], 0.0, 0.0
        for folds in phases:
            kept = [[r for r in f if cap is None or (r["to_end"] is not None and r["to_end"] <= cap)]
                    for f in folds]
            per.append(phase_stats(kept))
            capdays += sum(r["cap"] * r["held"] for f in kept for r in f)
            pnl_sum += sum(r["pnl"] for f in kept for r in f)
        rets = [p["ret"] for p in per]
        exb = [p["ex_best"] for p in per if p["ex_best"] is not None]
        cap_total = sum(p["cap"] for p in per)
        if base_cap is None:
            base_cap = cap_total
        name = f"within {cap} day{'s' if cap and cap > 1 else ''}" if cap else "no limit (live)"
        print(f"  {name:<22}{100 * sum(rets) / len(rets):>7.2f}%{100 * min(rets):>12.2f}%"
              f"{f'{sum(1 for x in rets if x > 0)}/{len(rets)}':>9}"
              f"{100 * sum(exb) / len(exb):>8.2f}%"
              f"{100 * pnl_sum / capdays if capdays else 0:>14.3f}%"
              f"{sum(p['n'] for p in per) / len(per):>16,.0f}"
              f"{100 * cap_total / base_cap:>8.0f}%")
    print("\nper $ per day is P&L over capital-time. A rule that earns less per dollar but frees")
    print("the money sooner can still earn more per year -- if there is something to put it into.")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
