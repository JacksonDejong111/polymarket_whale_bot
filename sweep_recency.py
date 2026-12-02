"""Should recent profit count for more than old profit when ranking?

Trailing net P&L weights a trade from 60 days ago exactly like one from
yesterday. If edges decay -- and the Favorite-Crew slot, silent for 28 days
while still ranked, suggests they do -- weighting recent performance harder
should pick wallets that are still good rather than wallets that used to be.
The risk is the usual one: less effective evidence per wallet, noisier picks.

Rank by  sum(pnl * exp(-age / tau))  over the ranking window, for several
half-lives. tau = infinity is the live rule.
"""

import math
import sys

import config
from pmlib import db
import walk_forward as wf
import sweep_ranking as sr

TAUS = [3, 7, 14, 30, 60, None]


def ranked(con, lo, hi, banned, tau):
    rows = con.execute(
        "SELECT wallet, net_pnl pnl, first_ts ts FROM positions "
        "WHERE resolved=1 AND first_ts>=? AND first_ts<? AND capital_at_risk>0",
        (lo, hi)).fetchall()
    score, count = {}, {}
    for r in rows:
        w = r["wallet"]
        count[w] = count.get(w, 0) + 1
        wt = 1.0 if tau is None else math.exp(-((hi - r["ts"]) / 86400.0) / tau)
        score[w] = score.get(w, 0.0) + r["pnl"] * wt
    elig = [w for w in score if w not in banned and count[w] >= sr.MIN_POS]
    elig.sort(key=lambda w: score[w], reverse=True)
    return elig[:sr.N]


def main():
    con = db.init()
    wins = wf.windows()
    banned = set(r["wallet"] for r in con.execute(
        "SELECT wallet FROM wallet_metrics WHERE is_market_maker=1"))
    banned |= set(r["wallet"] for r in con.execute(
        "SELECT wallet FROM wallet_metrics WHERE api_completeness IS NOT NULL "
        "AND api_completeness < ?", (config.API_COMPLETENESS_FLOOR,)))
    print(f"rank by exponentially time-weighted P&L; top {sr.N}, moneyline only\n")
    print(f"{'half-life':>10}{'return':>9}{'95% CI':>21}{'folds+':>8}{'worst':>9}{'positions':>11}")
    print("-" * 68)
    for tau in TAUS:
        allr, fr = [], []
        for i in range(len(wins) - 1):
            tr, te = wins[i], wins[i + 1]
            rows = sr.score(con, ranked(con, tr[0], tr[1], banned, tau), te[0], te[1])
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
        lab = "none (live)" if tau is None else f"{tau}d"
        ci = f"[{100*lo_:+.1f}%, {100*hi_:+.1f}%]"
        print(f"{lab:>10}{100*sum(r['pnl'] for r in allr)/cap:>8.2f}%{ci:>21}"
              f"{f'{sum(1 for x in fr if x>0)}/{len(fr)}':>8}{100*min(fr):>8.2f}%{len(allr):>11,}")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
