"""How fast does a ranked list go stale -- is re-ranking every 61 days right?

The live bot re-ranks every REBALANCE_DAYS=61, matching the walk-forward's fold
length. That cadence was inherited, not tested. If a list's edge holds for
several windows after it is ranked, re-ranking that often only adds turnover;
if it decays within one window, 61 days is too slow.

Each fold's training window produces a list. That list is then scored on EVERY
later window, not just the next one, and results are grouped by how many
windows after ranking the score was taken -- the list's age. The live policy
only ever uses age 1.
"""

import sys

import config
from pmlib import db
import walk_forward as wf
import sweep_ranking as sr


def banned_set(con):
    b = {r["wallet"] for r in con.execute(
        "SELECT wallet FROM wallet_metrics WHERE is_market_maker=1")}
    b |= {r["wallet"] for r in con.execute(
        "SELECT wallet FROM wallet_metrics WHERE api_completeness IS NOT NULL "
        "AND api_completeness < ?", (config.API_COMPLETENESS_FLOOR,))}
    return b


def main():
    con = db.connect()
    wins = wf.windows()
    banned = banned_set(con)
    by_age = {}
    for i in range(len(wins) - 1):
        stats = sr.wallet_stats(con, wins[i][0], wins[i][1])
        ws = sr.pick_ranked(stats, banned, sr.METRICS["net_pnl (live)"])
        for j in range(i + 1, len(wins)):
            rows = sr.score(con, ws, wins[j][0], wins[j][1])
            if not rows:
                continue
            d = by_age.setdefault(j - i, {"rows": [], "folds": []})
            d["rows"] += rows
            c = sum(r["cap"] for r in rows)
            if c > 0:
                d["folds"].append(sum(r["pnl"] for r in rows) / c)
    days = (wins[0][1] - wins[0][0]) / 86400.0
    print(f"list ranked once, then scored on each later window "
          f"(one window = {days:.0f} days); top {sr.N}, moneyline only\n")
    print(f"{'age':>5}{'days since ranking':>20}{'return':>9}{'95% CI':>21}"
          f"{'windows+':>10}{'positions':>11}")
    print("-" * 78)
    for age in sorted(by_age):
        d = by_age[age]
        cap = sum(r["cap"] for r in d["rows"])
        ret = sum(r["pnl"] for r in d["rows"]) / cap
        lo_, hi_ = sr.boot(d["rows"])
        ci = f"[{100*lo_:+.1f}%, {100*hi_:+.1f}%]"
        fr = d["folds"]
        span = f"{(age - 1) * days:.0f}-{age * days:.0f}"
        print(f"{age:>5}{span:>20}{100*ret:>8.2f}%{ci:>21}"
              f"{f'{sum(1 for x in fr if x > 0)}/{len(fr)}':>10}{len(d['rows']):>11,}")
    print("\nage 1 is what re-ranking every window buys. If later ages hold up, "
          "re-ranking less often costs little.")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
