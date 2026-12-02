"""How often to re-rank, whether to keep incumbents, and a leak check on ranking.

The live list is meant to be refreshed every 61 days, the fold length. Re-ranking
more often follows wallets that are hot now, but it also churns the list on
noise. Hysteresis is the middle path: a followed wallet keeps its place while it
stays inside the top 15 or 20, and only vacancies are filled from the top.

Every variant scores the same stretch -- the five test folds end to end -- with
each position attributed to the fold it was entered in, so each row compares
directly with the 10.66% baseline, which is the first row. The lookback stays at
61 days throughout; sweep_lookback.py varies that separately.

The last block checks something every sweep so far shares. A wallet's trailing
P&L includes positions it entered inside the ranking window that SETTLED after
the window closed -- a futures bet placed in week eight may resolve during the
fold being scored. Ranking on the last day of the window, nobody could have known
those outcomes. "known outcomes only" ranks on what had settled by then. If the
baseline drops materially under that rule, every earlier result is inflated by
roughly the same amount.
"""

import sys

import sweep_common as sc

GROUPS = [
    ("RE-RANK FREQUENCY", [
        ("re-rank every 61 days (live)", 61, False, None),
        ("re-rank every 30 days", 30, False, None),
        ("re-rank every 14 days", 14, False, None),
        ("re-rank every 7 days", 7, False, None),
    ]),
    ("HYSTERESIS -- keep a followed wallet while it stays inside the top K", [
        ("every 61 days, keep while in top 15", 61, False, 15),
        ("every 61 days, keep while in top 20", 61, False, 20),
        ("every 30 days, keep while in top 20", 30, False, 20),
        ("every 14 days, keep while in top 20", 14, False, 20),
        ("every 7 days, keep while in top 20", 7, False, 20),
    ]),
    ("LEAK CHECK -- rank only on outcomes settled before the ranking moment", [
        ("every 61 days, known outcomes only", 61, True, None),
        ("every 14 days, known outcomes only", 14, True, None),
        ("every 7 days, known outcomes only", 7, True, None),
    ]),
]


def run(con, bad, wins, every, known, keep_within, offset=0, grace=0):
    """Score the test folds end to end, re-ranking every `every` days. `offset`
    moves the first re-rank to that many days after the start, shifting the whole
    schedule. `grace` lets a known-outcomes ranking see outcomes settled up to
    that many seconds AFTER the ranking moment -- a diagnostic nobody could run."""
    start, end = wins[1][0], wins[-1][1]
    step = wins[1][0] - wins[0][0]
    folds = [[] for _ in range(len(wins) - 1)]
    first = start + (offset or every) * sc.DAY
    cuts = [start] + list(range(first, end, every * sc.DAY)) + [end]
    picks, fresh, reranks = [], 0, 0
    for t, t1 in zip(cuts, cuts[1:]):
        order = sc.ranked(con, t - step, t, bad, known_by=t + grace if known else None)
        inner = set(order[:keep_within]) if keep_within else set()
        new = [w for w in picks if w in inner]
        for w in order:
            if len(new) >= sc.N:
                break
            if w not in new:
                new.append(w)
        if picks:
            fresh += len(set(new) - set(picks))
            reranks += 1
        picks = new
        for r in sc.copy_rows(con, picks, t, t1):
            folds[int((r["ts"] - start) // step)].append(r)
        t = t1
    return folds, (fresh / reranks) if reranks else 0.0


def main():
    con = sc.connect()
    bad = sc.banned(con)
    wins = sc.windows()
    print(f"scored on the {len(wins) - 1} test folds end to end; top {sc.N}, 61-day lookback, "
          f"moneyline, {sc.LO:.2f}-{sc.HI:.2f}, their stake >= ${sc.MIN_STAKE:.0f}")
    results = []
    for title, variants in GROUPS:
        rows = []
        for name, every, known, keep in variants:
            folds, churn = run(con, bad, wins, every, known, keep)
            rows.append((name, folds, churn))
        results.append((title, rows))
    base = results[0][1][0][1]
    lo, hi = sc.wallet_ci(base)
    print(f"live rule 95% interval, resampling whole wallets: [{100 * lo:+.1f}%, {100 * hi:+.1f}%]\n")
    print(sc.header())
    for title, rows in results:
        print(f"\n{title}")
        for name, folds, churn in rows:
            extra = f"   {churn:.1f} new wallets per re-rank" if churn else ""
            print(sc.line("  " + name, folds, base, extra=extra))
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
