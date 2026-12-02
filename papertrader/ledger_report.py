"""Full accounting: every trade, the running P&L, and everything still open.

    python ledger_report.py            everything
    python ledger_report.py --open     only the open book
    python ledger_report.py --closed   only settled trades
    python ledger_report.py --csv      machine-readable, for a spreadsheet

Booked P&L uses the whale's fill price, which is what the walk-forward measured.
The slippage-adjusted column is what the same trades were worth at prices
actually resting on the book when we copied. Both are shown because the gap
between them is the thing worth watching.
"""

import csv
import datetime as dt
import sys

try:
    from zoneinfo import ZoneInfo
except ImportError:
    ZoneInfo = None

import config
from pmpaper import db, ledger, names, poller, reconcile


def tz():
    try:
        return ZoneInfo(config.REPORT_TZ) if ZoneInfo else dt.timezone.utc
    except Exception:
        return dt.timezone.utc


Z = tz()


def when(ts):
    return dt.datetime.fromtimestamp(ts, Z).strftime("%b %d %H:%M") if ts else "-"


def money(v):
    return f"{'+' if v >= 0 else '-'}${abs(v):,.2f}"


def closed_rows(con):
    return con.execute(
        """SELECT * FROM positions WHERE final_pnl IS NOT NULL
           ORDER BY closed_ts""").fetchall()


def open_rows(con):
    return con.execute(
        "SELECT * FROM positions WHERE status='open' ORDER BY opened_ts").fetchall()


def print_closed(con, rows):
    if not rows:
        print("no settled trades yet\n")
        return
    print(f"SETTLED TRADES ({len(rows)})")
    print(f"{'closed':<13}{'wallet':<14}{'entry':>7}{'exit':>7}{'stake':>9}"
          f"{'P&L':>11}{'  result':<10}market")
    print("-" * 108)
    for r in rows:
        basis = r["cost_basis"] or r["cost"] or 0
        res = r["resolution"] or ("SOLD" if r["status"] == "closed_sold" else "?")
        exitpx = r["mark_price"] if r["mark_price"] is not None else 0.0
        print(f"{when(r['closed_ts']):<13}{names.label(r['wallet'])[:12]:<14}"
              f"{r['entry_price'] or 0:>7.3f}{exitpx:>7.3f}{basis:>9.2f}"
              f"{money(r['final_pnl']):>11}{'  ' + res:<10}{(r['title'] or '')[:44]}")
    staked = sum((r["cost_basis"] or r["cost"] or 0) for r in rows)
    pnl = sum(r["final_pnl"] for r in rows)
    wins = sum(1 for r in rows if r["final_pnl"] > 0)
    print("-" * 108)
    print(f"{'':13}{'':14}{'':14}{staked:>9.2f}{money(pnl):>11}"
          f"   {wins}W/{len(rows) - wins}L")
    if staked > 0:
        print(f"{'':46}return on capital deployed: {100 * pnl / staked:+.2f}%")
    print()


def iso_ts(s):
    if not s:
        return None
    t = str(s).strip().replace("Z", "+00:00")
    if " " in t and "T" not in t:
        t = t.replace(" ", "T", 1)
    if t.endswith("+00"):
        t += ":00"
    try:
        return int(dt.datetime.fromisoformat(t).timestamp())
    except ValueError:
        return None


def settles_at(con, r):
    """When the market is scheduled to settle, from the cached market row; asked
    once and stored. A market whose scheduled end has passed is waiting on the
    resolver, not on the game."""
    cid = r["condition_id"]
    if not cid:
        return None
    m = con.execute("SELECT end_date, game_start FROM markets WHERE condition_id=?",
                    (cid,)).fetchone()
    if not m or not m["end_date"]:
        m = poller.market_info(con, cid, max_age_s=0)
    if not m:
        return None
    return iso_ts(m["end_date"]) or iso_ts(m["game_start"])


def in_words(ts, now):
    if ts is None:
        return "unknown"
    d = ts - now
    if d < 0:
        return "any time"
    if d < 3600:
        return f"in {d // 60}m"
    if d < 86400:
        return f"in {d // 3600}h"
    return f"in {d // 86400}d"


def print_open(con, rows):
    if not rows:
        print("no open positions\n")
        return
    now = int(dt.datetime.now(dt.timezone.utc).timestamp())
    ends = {r["id"]: settles_at(con, r) for r in rows}
    rows = sorted(rows, key=lambda r: (ends[r["id"]] is None, ends[r["id"]] or 0))
    print(f"OPEN POSITIONS ({len(rows)}), soonest to settle first")
    print(f"{'settles':<14}{'when':<10}{'wallet':<13}{'entry':>7}{'mark':>7}{'stake':>9}"
          f"{'unreal':>10}  market")
    print("-" * 116)
    cost = val = 0.0          # marked positions only -- see the note below
    unmarked_cost = 0.0
    unmarked = 0
    for r in rows:
        c = r["cost"] or 0
        if r["mark_price"] is not None and r["shares"]:
            cost += c
            v = r["shares"] * r["mark_price"]
            val += v
            u = money(v - c)
            mk = f"{r['mark_price']:>7.3f}"
        else:
            unmarked += 1
            unmarked_cost += c
            v, u, mk = 0.0, "   no mark", f"{'-':>7}"
        e = ends[r["id"]]
        print(f"{(when(e) if e else '-'):<14}{in_words(e, now):<10}"
              f"{names.label(r['wallet'])[:11]:<13}"
              f"{r['entry_price'] or 0:>7.3f}{mk}{c:>9.2f}{u:>10}  {(r['title'] or '')[:40]}")
    print("-" * 116)
    # Marked positions only. Counting unmarked cost against zero value would
    # report a loss on positions we simply cannot price, which is a different
    # thing from a position that is losing.
    print(f"{'':13}{'':14}{'  marked':<14}{cost:>9.2f}{val:>9.2f}{money(val - cost):>10}")
    if unmarked:
        print(f"{'':13}{'':14}{'  unmarked':<14}{unmarked_cost:>9.2f}"
              f"{'-':>9}{'  no price':>10}   ({unmarked} positions)")
        print(f"{'':46}total at cost ${cost + unmarked_cost:,.2f}")
    print()


def print_summary(con):
    t = ledger.totals(con)
    a = ledger.adjusted(con)
    m = reconcile.unrealized(con)
    print("SUMMARY")
    print(f"  settled            {t['closed_count']} trades "
          f"({t['wins']}W / {t['losses']}L)")
    print(f"  realised P&L       {money(t['realized'])}")
    if a.get("n"):
        print(f"  after slippage     {money(a['real'])}"
              f"   (slippage cost {money(-a['drag'])})")
    print(f"  open               {t['open_count']} positions, "
          f"${t['open_cost']:,.2f} at cost")
    if m["n_marked"]:
        print(f"  marked to market   ${m['market_value']:,.2f} "
              f"-> unrealised {money(m['unrealized'])}")
    total = t["realized"] + m["unrealized"]
    print(f"  TOTAL incl. open   {money(total)}")
    if config.PAPER_BANKROLL:
        print(f"  on ${config.PAPER_BANKROLL:,.0f} bankroll  "
              f"{100 * total / config.PAPER_BANKROLL:+.3f}%")
    # concentration -- one trade carrying the result is the thing to watch
    rows = closed_rows(con)
    gains = sorted((r["final_pnl"] for r in rows if r["final_pnl"] > 0), reverse=True)
    if gains and sum(gains) > 0:
        print(f"  biggest single win {money(gains[0])} = "
              f"{100 * gains[0] / sum(gains):.0f}% of all gains")
    print()


def to_csv(con):
    w = csv.writer(sys.stdout)
    w.writerow(["status", "wallet", "opened", "closed", "market", "outcome",
                "entry", "exit_or_mark", "stake", "pnl", "resolution"])
    for r in list(closed_rows(con)) + list(open_rows(con)):
        w.writerow([r["status"], names.label(r["wallet"]), when(r["opened_ts"]),
                    when(r["closed_ts"]), r["title"], r["outcome"],
                    r["entry_price"], r["mark_price"],
                    r["cost_basis"] or r["cost"], r["final_pnl"], r["resolution"]])


def main():
    con = db.init()
    names.load(con)
    if "--csv" in sys.argv:
        to_csv(con)
        return 0
    only_open = "--open" in sys.argv
    only_closed = "--closed" in sys.argv
    print()
    if not only_open:
        print_closed(con, closed_rows(con))
    if not only_closed:
        print_open(con, open_rows(con))
    if not (only_open or only_closed):
        print_summary(con)
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
