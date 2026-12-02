"""Does the result depend on WHEN the list is re-ranked?

Every walk-forward so far re-ranked on the fold boundaries, the only schedule
ever tested. sweep_rebalance.py then showed re-ranking every 14 or 7 days
collapsing the return to about zero, which raises an uncomfortable possibility:
that 61 days is not a good interval so much as the one phase that happened to
work. If the result is real, shifting the same 61-day schedule by 10 to 50 days
should leave it roughly where it is.

Each schedule is run twice: ranked as every sweep has ranked (all outcomes of
positions entered in the window), and on outcomes settled by the ranking moment,
the only form a live operator can actually run.
"""

import sys

import sweep_common as sc
from sweep_rebalance import run

OFFSETS = [0, 10, 20, 30, 40, 50]


def main():
    con = sc.connect()
    bad = sc.banned(con)
    wins = sc.windows()
    print(f"re-rank every 61 days, schedule shifted; scored on the {len(wins) - 1} test folds "
          f"end to end; top {sc.N}, moneyline, {sc.LO:.2f}-{sc.HI:.2f}")
    for known in (False, True):
        rows = [(off, run(con, bad, wins, 61, known, None, offset=off)[0]) for off in OFFSETS]
        base = rows[0][1]
        title = ("KNOWN OUTCOMES ONLY -- what a live operator can run" if known
                 else "AS EVERY SWEEP RANKED -- sees outcomes settled after the ranking moment")
        print(f"\n{title}")
        print(sc.header())
        for off, folds in rows:
            name = "on fold boundaries" if off == 0 else f"shifted {off} days"
            print(sc.line("  " + name, folds, base))
        rets = [sc.summary(f)["ret"] for _, f in rows]
        print(f"  across the {len(rets)} phases: mean {100 * sum(rets) / len(rets):.2f}%, "
              f"range {100 * min(rets):.2f}% to {100 * max(rets):.2f}%")
    print("\nA wide range across phases means the fold-boundary figure is one draw from a spread,")
    print("and the mean across phases is the better estimate of what a live schedule earns.")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
