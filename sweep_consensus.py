"""When several top wallets take the SAME bet, is that bet better?

Three of the live ten enter identical markets within a median of zero minutes,
which was treated as redundancy -- and as a selection rule, forcing the list to
avoid it cost 0.75pp. But overlap may carry information at the TRADE level:
a position several independently ranked wallets agree on could be a stronger
signal than one wallet acting alone. Or, since the overlapping trio behaves like
one operator, agreement could just be the same bet counted three times.

This splits each fold's copied positions by how many of the selected wallets
held that exact outcome token, then scores each group -- and, separately, a
larger N=20 selection, where independent agreement is more likely to occur.
"""

import sys

import config
from pmlib import db
import walk_forward as wf
import sweep_ranking as sr


def fold_positions(con, ws, lo, hi):
    if not ws:
        return []
    q = ",".join("?" * len(ws))
    return con.execute(
        "SELECT p.wallet, p.token_id, p.net_pnl pnl, p.capital_at_risk cap "
        "FROM positions p JOIN market_kind k ON k.condition_id=p.condition_id "
        "WHERE p.resolved=1 AND p.first_ts>=? AND p.first_ts<? "
        "  AND p.capital_at_risk>=50 AND p.entry_price BETWEEN 0.30 AND 0.90 "
        f"  AND p.wallet IN ({q}) AND k.kind='moneyline'",
        [lo, hi] + list(ws)).fetchall()


def run(con, wins, banned, n_select):
    groups = {}
    folds = {}
    for i in range(len(wins) - 1):
        tr, te = wins[i], wins[i + 1]
        stats = sr.wallet_stats(con, tr[0], tr[1])
        elig = sorted(((w, s) for w, s in stats.items() if w not in banned),
                      key=lambda x: x[1]["pnl"], reverse=True)
        ws = [w for w, _ in elig[:n_select]]
        rows = fold_positions(con, ws, te[0], te[1])
        holders = {}
        for r in rows:
            holders.setdefault(r["token_id"], set()).add(r["wallet"])
        for r in rows:
            k = len(holders[r["token_id"]])
            label = "1 (solo)" if k == 1 else ("2" if k == 2 else "3+")
            g = groups.setdefault(label, [0.0, 0.0, 0])
            g[0] += r["pnl"]
            g[1] += r["cap"]
            g[2] += 1
            f = folds.setdefault(label, {}).setdefault(i, [0.0, 0.0])
            f[0] += r["pnl"]
            f[1] += r["cap"]
    print(f"top {n_select} by trailing net P&L -- positions grouped by how many "
          f"selected wallets held the same outcome")
    print(f"  {'wallets agreeing':<18}{'positions':>11}{'capital':>14}{'return':>10}{'folds+':>9}")
    for label in ("1 (solo)", "2", "3+"):
        if label not in groups:
            continue
        p, c, n = groups[label]
        fr = [v[0] / v[1] for v in folds[label].values() if v[1] > 0]
        print(f"  {label:<18}{n:>11,}{c:>14,.0f}{100*p/c:>9.2f}%"
              f"{f'{sum(1 for x in fr if x>0)}/{len(fr)}':>9}")
    print()


def main():
    con = db.init()
    wins = wf.windows()
    b = set(r["wallet"] for r in con.execute(
        "SELECT wallet FROM wallet_metrics WHERE is_market_maker=1"))
    b |= set(r["wallet"] for r in con.execute(
        "SELECT wallet FROM wallet_metrics WHERE api_completeness IS NOT NULL "
        "AND api_completeness < ?", (config.API_COMPLETENESS_FLOOR,)))
    for n in (10, 20):
        run(con, wins, b, n)
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
