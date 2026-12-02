"""Regenerate wallets.json and the competition skip list from the research database.

The strategy is a rolling ranking, not a fixed list. Run this every
config.REBALANCE_DAYS against a REFRESHED research database. Two things both have
to be true for the output to mean anything:

  1. The research database has been re-collected recently. Ranking on stale
     positions re-picks whoever was best months ago, which is the decayed
     leaderboard problem this project exists to avoid.
  2. Market-maker flags and API-completeness have been recomputed, since the
     exclusions depend on them.

What it ranks on (STRATEGY.md): net P&L over the trailing
config.REBALANCE_LOOKBACK_DAYS, counting only positions whose outcome had SETTLED
by the end of the data. Counting outcomes that settled later -- long-dated
futures, mostly -- inflated every earlier backtest by more than two points, and no
live ranking can see them. Top 10, excluding market-maker-like and incomplete
wallets.

It also writes skip_competitions.json: the competitions where those ten wallets'
copyable positions lost money over the same window (pmpaper/competitions.py).

A six-month lookback ranks some wallets that have since stopped betting.
--active-days N skips any without a copyable entry in the last N days and fills
from further down. In the research that made the same money on more trades with a
slightly worse worst stretch, so it is optional (STRATEGY.md, sweep_activity.py).

This reads the research database (the big one), not the paper database.

    python rerank.py --research-db ../data/polymarket.db
    python rerank.py --research-db ../data/polymarket.db --apply
    python rerank.py --research-db ../data/polymarket.db --active-days 30 --apply
"""

import argparse
import datetime as dt
import json
import re
import sqlite3
import sys
from pathlib import Path

import config
from pmpaper import competitions

ROOT = Path(__file__).parent
SCAN = 60


def _utc(ts):
    """Timezone-aware UTC. datetime.utcfromtimestamp is deprecated from Python
    3.12 and the target box runs 3.14, so use the aware form."""
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc)


def _copyable(con, select, where, args):
    """Rows for copyable positions: entry inside the band, their stake at least
    MIN_THEIR_STAKE, moneyline only -- from the research database's market_kind
    table when it exists, otherwise by the bot's own prop pattern on the market
    question, which is what the live filter checks."""
    kind = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                       "AND name='market_kind'").fetchone() is not None
    sql = ("SELECT " + ("" if kind else "m.question question, ") + select
           + " FROM positions p JOIN markets m ON m.condition_id=p.condition_id"
           + (" JOIN market_kind k ON k.condition_id=p.condition_id" if kind else "")
           + " WHERE p.capital_at_risk>=? AND p.entry_price BETWEEN ? AND ? AND " + where
           + (" AND k.kind='moneyline'" if kind else ""))
    rows = [dict(r) for r in con.execute(
        sql, [config.MIN_THEIR_STAKE, config.ENTRY_MIN, config.ENTRY_MAX] + list(args))]
    if kind:
        return rows
    prop = re.compile(config.PROP_MARKET, re.I)
    return [r for r in rows if not prop.search(r["question"] or "")]


def copyable_rows(con, wallets, lo, hi):
    """The selected wallets' copyable positions settled inside the window."""
    q = ",".join("?" * len(wallets))
    return _copyable(con, "m.slug slug, p.net_pnl pnl, p.capital_at_risk cap",
                     f"p.resolved=1 AND p.first_ts>=? AND p.first_ts<? AND p.resolution_ts<? "
                     f"AND p.wallet IN ({q})", [lo, hi, hi] + list(wallets))


def active_wallets(con, wallets, since, hi):
    """Wallets with at least one copyable entry in [since, hi), settled or not."""
    q = ",".join("?" * len(wallets))
    return {r["w"] for r in _copyable(con, "p.wallet w",
                                      f"p.first_ts>=? AND p.first_ts<? AND p.wallet IN ({q})",
                                      [since, hi] + list(wallets))}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--research-db", required=True)
    ap.add_argument("--days", type=int, default=config.REBALANCE_LOOKBACK_DAYS)
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--min-positions", type=int, default=20)
    ap.add_argument("--completeness-floor", type=float, default=0.65)
    ap.add_argument("--active-days", type=int, default=0,
                    help="require a copyable entry in this many days before the end of the data")
    ap.add_argument("--apply", action="store_true",
                    help="write wallets.json and skip_competitions.json")
    a = ap.parse_args()

    con = sqlite3.connect(a.research_db)
    con.row_factory = sqlite3.Row

    newest = con.execute("SELECT MAX(first_ts) t FROM positions").fetchone()["t"]
    if not newest:
        print("research database has no positions", file=sys.stderr)
        return 1
    age_days = (dt.datetime.now(dt.timezone.utc).timestamp() - newest) / 86400.0
    hi, lo = newest, newest - a.days * 86400
    print(f"ranking window : {_utc(lo).date()} .. {_utc(hi).date()} "
          f"({a.days} days, outcomes settled by the end only)")
    if age_days > 7:
        print(f"WARNING: newest position in the research DB is {age_days:.0f} days old.\n"
              f"         Re-collect before trusting this ranking.", file=sys.stderr)

    excluded = {r["wallet"] for r in con.execute(
        """SELECT DISTINCT wallet FROM wallet_metrics
           WHERE is_market_maker=1
              OR (api_completeness IS NOT NULL AND api_completeness < ?)""",
        (a.completeness_floor,))}

    rows = con.execute(
        """SELECT wallet, SUM(net_pnl) pnl, SUM(capital_at_risk) cap, COUNT(*) n
           FROM positions
           WHERE resolved=1 AND first_ts>=? AND first_ts<? AND capital_at_risk>0
             AND return_per_dollar IS NOT NULL
             AND resolution_ts IS NOT NULL AND resolution_ts<?
           GROUP BY wallet HAVING n >= ?""", (lo, hi, hi, a.min_positions)).fetchall()
    cand = sorted((r for r in rows if r["wallet"] not in excluded),
                  key=lambda r: -r["pnl"])
    print(f"eligible       : {len(cand)}   excluded: {len(excluded)}")
    if a.active_days:
        alive = active_wallets(con, [r["wallet"] for r in cand[:SCAN]],
                               hi - a.active_days * 86400, hi)
        cand = [r for r in cand[:SCAN] if r["wallet"] in alive]
        print(f"active         : {len(cand)} of the top {SCAN} placed a copyable bet "
              f"in the last {a.active_days} days")
    if not cand:
        print("no eligible wallets", file=sys.stderr)
        return 1

    top = [r["wallet"] for r in cand[:a.top]]
    print(f"\n{'#':>3} {'wallet':<44}{'net P&L':>13}{'capital':>13}{'ret':>8}{'pos':>6}")
    for i, r in enumerate(cand[:a.top], 1):
        print(f"{i:>3} {r['wallet']:<44}{r['pnl']:>+13,.0f}{r['cap']:>13,.0f}"
              f"{100 * r['pnl'] / r['cap']:>7.1f}%{r['n']:>6}")

    crow = copyable_rows(con, top, lo, hi)
    skip = competitions.losers(crow)
    print(f"\ncompetitions to skip, from {len(crow)} copyable positions of these wallets:")
    for k, v in skip.items():
        print(f"   {k:<10}{v['pnl']:>+13,.0f} on {v['capital']:>12,.0f} "
              f"over {v['positions']} positions")
    if not skip:
        print("   none")

    current = set(config.wallets())
    added = [w for w in top if w not in current]
    dropped = [w for w in current if w not in top]
    print(f"\nchurn vs current list: +{len(added)} / -{len(dropped)}")
    for w in added:
        print(f"   ADD  {w}")
    for w in dropped:
        print(f"   DROP {w}")

    if a.apply:
        # Keep the previous list. If a rebalance turns out to be bad, you want to
        # know exactly what changed and when.
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        hist = ROOT / "wallets_history"
        hist.mkdir(exist_ok=True)
        (hist / f"wallets-{stamp}.json").write_text(config.WALLETS_FILE.read_text())
        config.WALLETS_FILE.write_text(json.dumps(top, indent=1))
        print(f"\nwrote {config.WALLETS_FILE}  (previous saved to wallets_history/wallets-{stamp}.json)")
        print(f"wrote {competitions.save(skip, lo, hi, 'rerank.py', len(crow))}")
        print("a running bot reloads both files on its own")
    else:
        print("\n(dry run - pass --apply to write wallets.json and skip_competitions.json)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
