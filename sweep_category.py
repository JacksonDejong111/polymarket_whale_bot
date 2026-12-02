"""Which KINDS of market make money for the wallets the ranking selects?

Every filter so far has been applied to the whole book. But the selected wallets
may earn their edge in some competitions and give it back in others -- Dota was
the lowest-returning large bucket at +9.63% while the rest of the book earned far
more, and that was measured in-sample on one wallet list.

This asks the out-of-sample version: for the wallets ranked into each fold, what
did their copied positions return in the FOLLOWING window, split by competition
(the market slug prefix, which encodes it) and by the coarse market category.
A bucket only matters if it holds real capital AND is consistently one sign
across folds, so both are reported.
"""

import sys

import config
from pmlib import db
import walk_forward as wf
import sweep_ranking as sr


def main():
    con = db.init()
    wins = wf.windows()
    banned = set(r["wallet"] for r in con.execute(
        "SELECT wallet FROM wallet_metrics WHERE is_market_maker=1"))
    banned |= set(r["wallet"] for r in con.execute(
        "SELECT wallet FROM wallet_metrics WHERE api_completeness IS NOT NULL "
        "AND api_completeness < ?", (config.API_COMPLETENESS_FLOOR,)))
    by_pfx, by_cat = {}, {}
    total_cap = 0.0
    for i in range(len(wins) - 1):
        tr, te = wins[i], wins[i + 1]
        stats = sr.wallet_stats(con, tr[0], tr[1])
        ws = sr.pick_ranked(stats, banned, sr.METRICS["net_pnl (live)"])
        if not ws:
            continue
        q = ",".join("?" * len(ws))
        rows = con.execute(
            "SELECT p.net_pnl pnl, p.capital_at_risk cap, m.slug s, m.category cat "
            "FROM positions p JOIN markets m ON m.condition_id=p.condition_id "
            "JOIN market_kind k ON k.condition_id=p.condition_id "
            "WHERE p.resolved=1 AND p.first_ts>=? AND p.first_ts<? "
            "  AND p.capital_at_risk>=50 AND p.entry_price BETWEEN 0.30 AND 0.90 "
            f"  AND p.wallet IN ({q}) AND k.kind='moneyline'",
            [te[0], te[1]] + ws).fetchall()
        for r in rows:
            total_cap += r["cap"]
            for key, table in (((r["s"] or "?").split("-")[0], by_pfx),
                               (r["cat"] or "?", by_cat)):
                d = table.setdefault(key, {"pnl": 0.0, "cap": 0.0, "n": 0, "folds": {}})
                d["pnl"] += r["pnl"]
                d["cap"] += r["cap"]
                d["n"] += 1
                f = d["folds"].setdefault(i, [0.0, 0.0])
                f[0] += r["pnl"]
                f[1] += r["cap"]

    def show(table, title, min_share):
        print(title)
        print(f"  {'bucket':<14}{'n':>7}{'capital':>13}{'% cap':>7}{'return':>9}{'folds+':>9}")
        rows = sorted(table.items(), key=lambda x: -x[1]["cap"])
        other = [0.0, 0.0, 0]
        for k, d in rows:
            if d["cap"] / total_cap < min_share:
                other[0] += d["pnl"]
                other[1] += d["cap"]
                other[2] += d["n"]
                continue
            fr = [v[0] / v[1] for v in d["folds"].values() if v[1] > 0]
            print(f"  {k[:13]:<14}{d['n']:>7,}{d['cap']:>13,.0f}{100*d['cap']/total_cap:>6.1f}%"
                  f"{100*d['pnl']/d['cap']:>8.2f}%{f'{sum(1 for x in fr if x>0)}/{len(fr)}':>9}")
        if other[1]:
            print(f"  {'(the rest)':<14}{other[2]:>7,}{other[1]:>13,.0f}"
                  f"{100*other[1]/total_cap:>6.1f}%{100*other[0]/other[1]:>8.2f}%")
        print()

    print(f"out-of-sample returns of the SELECTED wallets, by what they traded "
          f"(${total_cap:,.0f} across {len(wins)-1} folds)\n")
    show(by_cat, "by market category", 0.005)
    show(by_pfx, "by competition (slug prefix), buckets above 1% of capital", 0.01)
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
