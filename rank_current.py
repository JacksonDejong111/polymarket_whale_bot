"""Who would be followed today under each ranking lookback?

Ranks the panel as of the end of the research data on settled outcomes only --
the only way a live ranking can work -- for the lookbacks compared in
sweep_robust_config.py, and marks the wallets already in papertrader/wallets.json.

"copyable" is the slice the bot would actually copy: moneyline markets, entry
0.30-0.90, their stake at least $50. A wallet can rank on P&L made elsewhere and
still offer little to copy, and a long lookback can rank a wallet that has since
stopped trading -- "last copyable" shows when it last placed a bet the bot could
follow. --active-days skips wallets with no copyable entry in that many days and
fills their places from further down (see sweep_activity.py).

    python rank_current.py
    python rank_current.py --top 15 --lookbacks 61,120,180 --active-days 30
"""

import argparse
import datetime as dt
import json
import sys

import config
import sweep_common as sc
from sweep_activity import active_since

SCAN = 60


def day(ts):
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%d")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--lookbacks", default="61,120,180")
    ap.add_argument("--active-days", type=int, default=0)
    a = ap.parse_args()

    con = sc.connect()
    bad = sc.banned(con)
    t = config.WINDOW_END_TS
    live = {w.lower() for w in json.loads((config.ROOT / "papertrader" / "wallets.json").read_text())}
    gate = f", copyable entry required in the last {a.active_days} days" if a.active_days else ""
    print(f"ranked as of {day(t)} (end of the research data) on outcomes settled by then{gate}\n")

    for lb in [int(x) for x in a.lookbacks.split(",")]:
        lo = t - lb * sc.DAY
        order = sc.ranked(con, lo, t, bad, known_by=t)
        if a.active_days:
            alive = active_since(con, order[:SCAN], t - a.active_days * sc.DAY, t)
            order = [w for w in order[:SCAN] if w in alive]
        order = order[:a.top]
        q = ",".join("?" * len(order))
        stats = {r["w"]: r for r in con.execute(
            "SELECT p.wallet w, SUM(p.net_pnl) pnl, SUM(p.capital_at_risk) cap, COUNT(*) n "
            "FROM positions p WHERE p.resolved=1 AND p.capital_at_risk>0 "
            "  AND p.return_per_dollar IS NOT NULL AND p.first_ts>=? AND p.first_ts<? "
            f"  AND p.resolution_ts<? AND p.wallet IN ({q}) GROUP BY p.wallet",
            [lo, t, t] + order)}
        copy = {r["w"]: r for r in con.execute(
            "SELECT p.wallet w, SUM(p.net_pnl) pnl, COUNT(*) n "
            "FROM positions p JOIN market_kind k ON k.condition_id=p.condition_id "
            "WHERE p.resolved=1 AND p.first_ts>=? AND p.first_ts<? AND p.resolution_ts<? "
            "  AND p.capital_at_risk>=? AND p.entry_price BETWEEN ? AND ? "
            f"  AND k.kind='moneyline' AND p.wallet IN ({q}) GROUP BY p.wallet",
            [lo, t, t, sc.MIN_STAKE, sc.LO, sc.HI] + order)}
        last = {r["w"]: r["ts"] for r in con.execute(
            "SELECT p.wallet w, MAX(p.first_ts) ts "
            "FROM positions p JOIN market_kind k ON k.condition_id=p.condition_id "
            "WHERE p.first_ts<? AND p.capital_at_risk>=? AND p.entry_price BETWEEN ? AND ? "
            f"  AND k.kind='moneyline' AND p.wallet IN ({q}) GROUP BY p.wallet",
            [t, sc.MIN_STAKE, sc.LO, sc.HI] + order)}

        print(f"LOOKBACK {lb} DAYS  ({day(lo)} .. {day(t)})  -- "
              f"{sum(1 for w in order if w in live)}/{len(order)} already followed")
        print(f"  {'#':>2}  {'wallet':<44}{'net P&L':>12}{'capital':>13}{'return':>8}{'positions':>11}"
              f"{'copyable':>10}{'copyable P&L':>14}{'last copyable':>15}  followed")
        for i, w in enumerate(order, 1):
            s = stats.get(w)
            c = copy.get(w)
            ret = f"{100 * s['pnl'] / s['cap']:.1f}%" if s and s["cap"] else "-"
            print(f"  {i:>2}  {w:<44}{s['pnl'] if s else 0:>+12,.0f}{s['cap'] if s else 0:>13,.0f}"
                  f"{ret:>8}{s['n'] if s else 0:>11,}{c['n'] if c else 0:>10,}"
                  f"{c['pnl'] if c else 0:>+14,.0f}{day(last[w]) if w in last else '-':>15}"
                  f"  {'yes' if w in live else ''}")
        print()
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
