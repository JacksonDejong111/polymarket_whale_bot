"""Is the weak 6-24 hour holding bucket its own effect, or just NHL?

sweep_holding.py found copied positions held 6-24 hours returning 3.41% on 30% of
capital, against 12.79% for 1-6 hours and 22.70% for 1-7 days. The pattern is not
monotonic, which usually means noise -- or a hidden second variable.

sweep_competition_nested.py then found NHL losing money consistently, with the
warning visible in advance. NHL games are typically bet hours before an evening
start and settle the same night -- squarely the 6-24 hour window. So the weak
bucket may simply be NHL.

This breaks the holding-period table down by competition, and repeats it with
NHL removed. If the 6-24h bucket recovers without NHL, holding period is not a
separate effect and needs no filter of its own.
"""

import sys

import config
from pmlib import db
import walk_forward as wf
import sweep_ranking as sr

BUCKETS = [(0, 21600, "< 6 hours"), (21600, 86400, "6-24 hours"),
           (86400, 7 * 86400, "1-7 days"), (7 * 86400, 10 ** 12, "> 7 days")]


def bucket(hp):
    for lo, hi, lab in BUCKETS:
        if lo <= hp < hi:
            return lab
    return None


def main():
    con = db.connect()
    wins = wf.windows()
    banned = {r["wallet"] for r in con.execute(
        "SELECT wallet FROM wallet_metrics WHERE is_market_maker=1")}
    banned |= {r["wallet"] for r in con.execute(
        "SELECT wallet FROM wallet_metrics WHERE api_completeness IS NOT NULL "
        "AND api_completeness < ?", (config.API_COMPLETENESS_FLOOR,))}

    rows = []
    for i in range(len(wins) - 1):
        tr, te = wins[i], wins[i + 1]
        ws = sr.pick_ranked(sr.wallet_stats(con, tr[0], tr[1]), banned,
                            sr.METRICS["net_pnl (live)"])
        if not ws:
            continue
        q = ",".join("?" * len(ws))
        rows += con.execute(
            "SELECT p.net_pnl pnl, p.capital_at_risk cap, p.holding_period_s hp, m.slug s "
            "FROM positions p JOIN markets m ON m.condition_id=p.condition_id "
            "JOIN market_kind k ON k.condition_id=p.condition_id "
            "WHERE p.resolved=1 AND p.first_ts>=? AND p.first_ts<? "
            "  AND p.capital_at_risk>=50 AND p.entry_price BETWEEN 0.30 AND 0.90 "
            f"  AND p.wallet IN ({q}) AND k.kind='moneyline' "
            "  AND p.holding_period_s IS NOT NULL",
            [te[0], te[1]] + ws).fetchall()

    def table(sel, title):
        agg = {}
        total = 0.0
        for r in sel:
            b = bucket(r["hp"])
            if not b:
                continue
            d = agg.setdefault(b, [0.0, 0.0, 0])
            d[0] += r["pnl"]
            d[1] += r["cap"]
            d[2] += 1
            total += r["cap"]
        print(title)
        print(f"  {'held':<12}{'n':>7}{'capital':>13}{'% cap':>8}{'return':>9}")
        for _, _, lab in BUCKETS:
            if lab not in agg:
                continue
            p, c, n = agg[lab]
            print(f"  {lab:<12}{n:>7,}{c:>13,.0f}{100*c/total:>7.1f}%{100*p/c:>8.2f}%")
        print()

    pfx = lambda r: (r["s"] or "?").split("-")[0]
    table(rows, "ALL copied positions")
    table([r for r in rows if pfx(r) != "nhl"], "with NHL removed")

    print("the 6-24 hour bucket, by competition (buckets with >= 2% of it):")
    mid = [r for r in rows if bucket(r["hp"]) == "6-24 hours"]
    tot = sum(r["cap"] for r in mid)
    comp = {}
    for r in mid:
        d = comp.setdefault(pfx(r), [0.0, 0.0, 0])
        d[0] += r["pnl"]
        d[1] += r["cap"]
        d[2] += 1
    print(f"  {'competition':<14}{'n':>6}{'capital':>13}{'% of bucket':>13}{'return':>9}")
    for k, (p, c, n) in sorted(comp.items(), key=lambda x: -x[1][1]):
        if tot and c / tot >= 0.02:
            print(f"  {k:<14}{n:>6,}{c:>13,.0f}{100*c/tot:>12.1f}%{100*p/c:>8.2f}%")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
