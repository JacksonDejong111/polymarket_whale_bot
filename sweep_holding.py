"""Do fast-resolving or slow-resolving copied trades earn more?

The median copied position resolves in about three hours, but two of the live
wallets hold most positions for days and a political or crypto future can sit
open for months. Slow positions tie up bankroll and, until the loss-settlement
fix, hid their losses. If they also earn less, a holding-period cap is a cheap
filter; if they earn more, they are worth the capital they lock up.

Holding period is only known after the fact, so this is diagnostic: it says
which KIND of trade the edge lives in. A live filter would need a proxy that is
available at entry, such as the market's scheduled end date.
"""

import sys

import config
from pmlib import db
import walk_forward as wf
import sweep_ranking as sr

BUCKETS = [(0, 3600, "< 1 hour"), (3600, 21600, "1-6 hours"),
           (21600, 86400, "6-24 hours"), (86400, 7 * 86400, "1-7 days"),
           (7 * 86400, 30 * 86400, "7-30 days"), (30 * 86400, 10 ** 12, "> 30 days")]


def main():
    con = db.connect()
    wins = wf.windows()
    banned = {r["wallet"] for r in con.execute(
        "SELECT wallet FROM wallet_metrics WHERE is_market_maker=1")}
    banned |= {r["wallet"] for r in con.execute(
        "SELECT wallet FROM wallet_metrics WHERE api_completeness IS NOT NULL "
        "AND api_completeness < ?", (config.API_COMPLETENESS_FLOOR,))}
    agg = {lab: {"pnl": 0.0, "cap": 0.0, "n": 0, "folds": {}} for _, _, lab in BUCKETS}
    total = 0.0
    for i in range(len(wins) - 1):
        tr, te = wins[i], wins[i + 1]
        ws = sr.pick_ranked(sr.wallet_stats(con, tr[0], tr[1]), banned,
                            sr.METRICS["net_pnl (live)"])
        if not ws:
            continue
        q = ",".join("?" * len(ws))
        rows = con.execute(
            "SELECT p.net_pnl pnl, p.capital_at_risk cap, p.holding_period_s hp "
            "FROM positions p JOIN market_kind k ON k.condition_id=p.condition_id "
            "WHERE p.resolved=1 AND p.first_ts>=? AND p.first_ts<? "
            "  AND p.capital_at_risk>=50 AND p.entry_price BETWEEN 0.30 AND 0.90 "
            f"  AND p.wallet IN ({q}) AND k.kind='moneyline' "
            "  AND p.holding_period_s IS NOT NULL",
            [te[0], te[1]] + ws).fetchall()
        for r in rows:
            for lo, hi, lab in BUCKETS:
                if lo <= r["hp"] < hi:
                    d = agg[lab]
                    d["pnl"] += r["pnl"]
                    d["cap"] += r["cap"]
                    d["n"] += 1
                    f = d["folds"].setdefault(i, [0.0, 0.0])
                    f[0] += r["pnl"]
                    f[1] += r["cap"]
                    total += r["cap"]
                    break
    print(f"selected wallets, out-of-sample, by how long the position was held "
          f"(${total:,.0f})\n")
    print(f"  {'held':<12}{'n':>7}{'capital':>13}{'% cap':>8}{'return':>9}{'folds+':>9}")
    for _, _, lab in BUCKETS:
        d = agg[lab]
        if not d["n"]:
            continue
        fr = [v[0] / v[1] for v in d["folds"].values() if v[1] > 0]
        print(f"  {lab:<12}{d['n']:>7,}{d['cap']:>13,.0f}{100*d['cap']/total:>7.1f}%"
              f"{100*d['pnl']/d['cap']:>8.2f}%{f'{sum(1 for x in fr if x > 0)}/{len(fr)}':>9}")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
