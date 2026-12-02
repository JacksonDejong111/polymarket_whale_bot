"""Undo the exits that were never exits.

Reconciliation used to read "gone from /positions" as "they sold", and with no
live mark available it priced the exit at the ENTRY price -- producing a P&L of
exactly $0.00 and closing the position before the resolution sweep could pay it
out. A winning position is redeemed on resolution and disappears, so this hit
winners specifically: every one became a fabricated break-even.

This reopens those positions rather than trying to compute what they should have
earned. Guessing the right P&L here would repeat the original mistake in the
other direction; restoring the position lets the fixed machinery settle it from
the market's actual resolution, which is the only authority on what it was worth.

    python repair_false_exits.py            show what would change
    python repair_false_exits.py --apply    reopen them and notify
"""

import sys

import config
from pmpaper import db, log, names, notify

LOGGER = log.get("repair")
EPS = 5e-3


def candidates(con):
    """Positions closed by RECONCILIATION with no sale of theirs behind it.

    Reconciliation infers an exit from a position disappearing out of the
    wallet's holdings. That inference is only as good as the holdings feed, and
    for at least one tracked wallet the feed is empty: zero of its last three
    buys appear in /positions and its portfolio value reports as $0 while it
    trades all day. Every position it opens therefore vanishes immediately and
    reads as an exit.

    A genuine sale we actually observed leaves a copied SELL fill. Anything
    closed without one was inferred, and the inference is what is in doubt --
    so those are the rows to restore. Reopening is safe even when the exit was
    real: the fixed reconciler re-closes anything that genuinely disappeared
    after being seen held, so a true exit simply re-detects at a proper price
    on the next cycle.
    """
    return con.execute(
        """SELECT p.* FROM positions p
           WHERE p.status='closed_sold' AND p.cost > 0
             AND NOT EXISTS (SELECT 1 FROM fills f
                             WHERE f.wallet=p.wallet AND f.token_id=p.token_id
                               AND f.side='SELL' AND f.copied=1)
           ORDER BY p.closed_ts""").fetchall()


def reopen(con, pos):
    shares = pos["cost"] / pos["entry_price"] if pos["entry_price"] else 0.0
    if shares <= 0:
        return 0.0
    con.execute(
        """UPDATE positions
           SET status='open', shares=?, final_pnl=NULL, closed_ts=NULL,
               realized_pnl=0, real_final_pnl=NULL, real_realized_pnl=0,
               real_shares=COALESCE(real_shares, ?), exit_quote_price=NULL,
               mark_price=NULL, mark_ts=NULL, mark_source=NULL,
               their_shares=NULL, their_seen_ts=NULL
           WHERE id=?""", (shares, shares, pos["id"]))
    return shares


def main():
    apply = "--apply" in sys.argv
    con = db.init()
    names.load(con)
    rows = candidates(con)
    if not rows:
        print("no falsely-closed positions found")
        return 0

    print(f"{'wallet':<15}{'cost':>8}{'entry':>7}{'exit':>7}{'booked':>9}  title")
    print("-" * 84)
    total = booked = 0.0
    for r in rows:
        total += r["cost"]
        booked += r["final_pnl"] or 0.0
        print(f"{names.label(r['wallet'])[:14]:<15}{r['cost']:>8.2f}"
              f"{r['entry_price'] or 0:>7.3f}{r['mark_price'] or 0:>7.3f}"
              f"{r['final_pnl'] or 0:>+9.2f}  {(r['title'] or '')[:36]}")
    print(f"\n{len(rows)} position(s), ${total:,.2f} of cost basis, "
          f"booked P&L {booked:+.2f} — none backed by a sale we actually saw")

    if not apply:
        print("\ndry run. re-run with --apply to reopen them.")
        return 0

    for r in rows:
        reopen(con, r)
    con.commit()
    print(f"\nreopened {len(rows)} position(s)")

    L = ["🔧 <b>Ledger correction</b>",
         f"{len(rows)} position(s) were closed as exits that never happened.",
         "",
         "Reconciliation inferred these from positions disappearing out of a "
         "wallet's holdings feed. That feed turns out not to track one of the "
         "followed wallets at all — none of its recent buys appear in it — so "
         "its positions vanished instantly and every one read as an exit. "
         "Winners are also redeemed and vanish the same way, which is why they "
         "kept closing at break-even before they could settle.",
         ""]
    for r in rows:
        L.append(f"  {names.tag(r['wallet'])} · ${r['cost']:,.2f} @ {r['entry_price']:.3f}")
        L.append(f"     {notify.esc((r['title'] or '')[:56])}")
    L.append("")
    L.append("<i>These are open again and will settle from their market's actual "
             "resolution. Expect real WON/LOST messages for them shortly. The "
             "running total was understated until now.</i>")
    if notify.send("\n".join(L)):
        print("correction notice sent to Telegram")
    else:
        print("could not deliver the correction notice; the ledger is still fixed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
