"""How much trading history should a wallet need before it can be selected?

A wallet enters the ranking once it has MIN_RESOLVED_POSITIONS resolved positions
in the window. Too low and the ranking fills with wallets riding a lucky handful
of trades -- the ratio metrics collapsed for exactly that reason. Too high and
genuinely skilled but less active traders are shut out as the pool shrinks.
"""

import sys

import config
from pmlib import db
import walk_forward as wf
import sweep_ranking as sr

THRESHOLDS = [5, 10, 20, 30, 50, 100, 200, 400]


def main():
    con = db.connect()
    wins = wf.windows()
    banned = {r["wallet"] for r in con.execute(
        "SELECT wallet FROM wallet_metrics WHERE is_market_maker=1")}
    banned |= {r["wallet"] for r in con.execute(
        "SELECT wallet FROM wallet_metrics WHERE api_completeness IS NOT NULL "
        "AND api_completeness < ?", (config.API_COMPLETENESS_FLOOR,))}
    live = config.MIN_RESOLVED_POSITIONS
    print(f"eligibility = at least T resolved positions in the ranking window "
          f"(live T = {live}); top {sr.N} by net P&L, moneyline only\n")
    print(f"{'T':>5}{'return':>9}{'95% CI':>21}{'folds+':>8}{'worst':>9}"
          f"{'positions':>11}{'eligible/fold':>15}")
    print("-" * 78)
    for t in sorted(set(THRESHOLDS + [live])):
        sr.MIN_POS = t          # wallet_stats reads this module global per call
        allr, fr, elig = [], [], []
        for i in range(len(wins) - 1):
            tr, te = wins[i], wins[i + 1]
            stats = sr.wallet_stats(con, tr[0], tr[1])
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
            continue
        cap = sum(r["cap"] for r in allr)
        lo_, hi_ = sr.boot(allr)
        ci = f"[{100*lo_:+.1f}%, {100*hi_:+.1f}%]"
        tag = "  <- live" if t == live else ""
        print(f"{t:>5}{100*sum(r['pnl'] for r in allr)/cap:>8.2f}%{ci:>21}"
              f"{f'{sum(1 for x in fr if x > 0)}/{len(fr)}':>8}{100*min(fr):>8.2f}%"
              f"{len(allr):>11,}{sum(elig)//len(elig):>15,}{tag}")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
