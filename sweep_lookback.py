"""How far back should the ranking look?

The live rule ranks on the trailing 61 days, matching the walk-forward's fold
length. That was a convenience, not a finding. A short window reacts to wallets
that are hot right now but ranks on less evidence; a long one is steadier but
keeps backing wallets whose edge has already decayed.

For each test fold, wallets are ranked on the L days ending at the fold's start
and scored on the fold itself -- so the scoring windows are identical for every
L and only the ranking lookback changes.
"""

import random
import sys

import config
from pmlib import db
import walk_forward as wf
import sweep_ranking as sr

LOOKBACKS = [15, 30, 45, 61, 90, 120, 180]


def main():
    con = db.init()
    wins = wf.windows()
    banned = sr_banned(con)
    print(f"ranking = trailing net P&L over L days; scored on folds 2-{len(wins)}; "
          f"top {sr.N}, moneyline only\n")
    print(f"{'lookback':>9}{'return':>9}{'95% CI':>21}{'folds+':>8}{'worst':>9}"
          f"{'positions':>11}{'eligible/fold':>15}")
    print("-" * 82)
    for L in LOOKBACKS:
        allr, fr, elig = [], [], []
        for i in range(1, len(wins)):
            te = wins[i]
            stats = sr.wallet_stats(con, te[0] - L * 86400, te[0])
            elig.append(len([w for w in stats if w not in banned]))
            ws = sr.pick_ranked(stats, banned, sr.METRICS["net_pnl (live)"])
            rows = sr.score(con, ws, te[0], te[1])
            if not rows:
                continue
            allr += rows
            c = sum(r["cap"] for r in rows)
            if c > 0:
                fr.append(sum(r["pnl"] for r in rows) / c)
        if not allr:
            print(f"{L:>8}d  no positions")
            continue
        cap = sum(r["cap"] for r in allr)
        lo_, hi_ = sr.boot(allr)
        ci = f"[{100*lo_:+.1f}%, {100*hi_:+.1f}%]"
        print(f"{L:>8}d{100*sum(r['pnl'] for r in allr)/cap:>8.2f}%{ci:>21}"
              f"{f'{sum(1 for x in fr if x>0)}/{len(fr)}':>8}{100*min(fr):>8.2f}%"
              f"{len(allr):>11,}{sum(elig)//len(elig):>15,}")
    con.close()
    return 0


def sr_banned(con):
    b = set(r["wallet"] for r in con.execute(
        "SELECT wallet FROM wallet_metrics WHERE is_market_maker=1"))
    b |= set(r["wallet"] for r in con.execute(
        "SELECT wallet FROM wallet_metrics WHERE api_completeness IS NOT NULL "
        "AND api_completeness < ?", (config.API_COMPLETENESS_FLOOR,)))
    return b


if __name__ == "__main__":
    sys.exit(main())
