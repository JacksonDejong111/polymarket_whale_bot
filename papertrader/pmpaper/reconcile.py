"""Reconcile paper positions against the wallets' LIVE holdings.

Two problems this exists to solve, both real and both measured.

**Invisible exits.** The data API's trades feed returns TAKER fills only. A whale
leaving via a resting sell order never appears there, so a ledger built purely
from the fill stream would hold a position the wallet has already left. Measured
on the tracked ten: only 7% of their positions are sold out entirely and another
5% partially, but SELL is just $250k of $4.3m in visible flow -- so the fills we
can see cannot be trusted to reveal an exit. Worse, 9% of their wallet-market
pairs involve buying BOTH outcomes, which closes exposure without ever emitting a
sell at all.

The `/positions` endpoint sidesteps all of it. It reports what a wallet holds
right now. A position that disappears, or shrinks, means they left -- whatever
mechanism they used. Comparing our open positions against it catches every exit
route with one call per wallet.

**Long-dated positions.** ~92% of copied capital resolves within a day, but the
crypto and politics futures run for months (median hold 10.0 and 3.1 days
respectively, against 0.06 for sports). Fast positions open and close; slow ones
open and stay, so the standing set of open positions fills up with the slow ones
and the bot looks stalled. The same endpoint returns `curPrice`, which is what
lets those be marked to market instead of sitting silently at cost.

Deliberate asymmetry: reductions are acted on, increases are not. If a wallet
ADDS via a maker order we cannot see the price they paid, so inventing one would
be fabricating a fill. Additions are only followed when they show up in the
trades feed with a real price attached.
"""

import time

import config
from pmpaper import dataapi, log, poller, quotes

LOGGER = log.get("reconcile")
EPS = 1e-9


def live_positions(wallet):
    """Every position the wallet currently holds, keyed by token id."""
    out = {}
    # Its own rate key and a slower rate: this is a burst of up to
    # RECONCILE_MAX_PAGES per wallet and must not crowd out the trade polls or
    # trip the shared limiter for everything else.
    for p in dataapi.positions(wallet, config.RECONCILE_PAGE, config.RECONCILE_MAX_PAGES,
                               rate_key="positions", per_sec=config.RECONCILE_RATE_PER_SEC):
        tok = str(p.get("asset") or "")
        if tok:
            out[tok] = p
    return out


def sync_wallet(con, wallet):
    """Compare our open positions for one wallet against what it actually holds.

    Returns a list of events: exits and trims. Marks are written in place.
    """
    ours = con.execute(
        "SELECT * FROM positions WHERE wallet=? AND status='open'", (wallet,)).fetchall()
    if not ours:
        return []
    live = live_positions(wallet)
    now = int(time.time())
    events = []

    for pos in ours:
        tok = pos["token_id"]
        theirs = live.get(tok)
        their_size = float(theirs.get("size") or 0) if theirs else 0.0

        # Mark to market. curPrice comes from Polymarket's own valuation, and is
        # 0 or 1 once a market has resolved, which is exactly what we want.
        if theirs and theirs.get("curPrice") is not None:
            con.execute(
                """UPDATE positions SET mark_price=?, mark_ts=?, mark_source='live',
                                        end_date=COALESCE(end_date, ?) WHERE id=?""",
                (float(theirs["curPrice"]), now, theirs.get("endDate"), pos["id"]))

        # A position they still hold but which is worthless and redeemable has
        # already lost -- the market resolved against it. Settle it now.
        #
        # Without this, winners and losers close on completely different clocks.
        # A winner is redeemed on resolution and DISAPPEARS from their holdings,
        # so reconciliation books it within minutes at 1.000. A loser lingers
        # here with curPrice 0 until Gamma marks the market closed and the
        # resolution sweep catches up, which can be hours. The ledger ends up
        # correct either way, but the notification stream shows a run of wins and
        # withholds the losses -- which is exactly the bias that makes a paper
        # run look trustworthy when it is not.
        if (theirs and theirs.get("redeemable")
                and float(theirs.get("curPrice") or 0) <= EPS
                and their_size > EPS and pos["shares"] > EPS):
            ev = _close(con, pos, 0.0, now, "resolved_lost")
            if ev:
                ev["action"] = "exited"
                ev["reason"] = "resolved_lost"
                events.append(ev)
            continue

        prev = pos["their_shares"]
        if prev is None:
            # First sighting: record the baseline, take no action. Without this a
            # position opened seconds ago would look like an exit.
            con.execute("UPDATE positions SET their_shares=?, their_seen_ts=? WHERE id=?",
                        (their_size, now, pos["id"]))
            continue

        if prev <= EPS:
            # We have never once observed them HOLDING this. An exit needs
            # positive evidence: something that was there and then was not.
            # Absence that was always absent means their /positions feed does
            # not surface this position at all -- measured on one tracked wallet,
            # /positions returned 27 rows, every one a redeemable loser and not a
            # single open position, while it was actively trading all morning.
            # Calling that an exit closed a fresh position roughly twenty minutes
            # after opening it, every time, and denied it the chance to resolve.
            con.execute("UPDATE positions SET their_shares=?, their_seen_ts=? WHERE id=?",
                        (their_size, now, pos["id"]))
            continue

        # Gone entirely. This does NOT prove they sold.
        #
        # A WINNING position is redeemed when its market resolves and vanishes
        # from /positions; a losing one lingers as redeemable=true with
        # curPrice=0. Measured on a tracked wallet: 27 of 27 positions returned
        # were redeemable losers and ZERO were still open, while it was actively
        # trading. So "absent" means resolved-and-won at least as often as it
        # means sold.
        #
        # Booking that as an exit used to fall through to the ENTRY price, since
        # a vanished position supplies no mark -- turning every winner into a
        # fabricated $0.00 break-even, and closing it before the resolution
        # sweep could pay it out properly.
        if their_size <= EPS:
            if _market_resolved(con, pos):
                continue                      # let check_resolutions settle it
            mark = _mark_for(con, pos, theirs)
            if mark is None:
                # Refuse to invent a price. Holding costs us a late exit; an
                # invented one corrupts the P&L permanently.
                LOGGER.info("%s vanished but cannot be priced; holding for resolution",
                            str(pos["token_id"])[:14])
                continue
            ev = _close(con, pos, mark, now, "exited")
            if ev:
                events.append(ev)
            continue

        # Shrunk materially -> partial exit, mirror the same fraction.
        if their_size < prev * (1.0 - config.EXIT_EPSILON):
            frac = 1.0 - (their_size / prev)
            mark = _mark_for(con, pos, theirs)
            if mark is None:
                continue
            ev = _trim(con, pos, frac, mark, now)
            con.execute("UPDATE positions SET their_shares=?, their_seen_ts=? WHERE id=?",
                        (their_size, now, pos["id"]))
            if ev:
                events.append(ev)
            continue

        con.execute("UPDATE positions SET their_shares=?, their_seen_ts=? WHERE id=?",
                    (their_size, now, pos["id"]))

    con.commit()
    return events


def _market_resolved(con, pos):
    """True when the market has settled, so the resolution sweep should pay it."""
    if not pos["condition_id"]:
        return False
    try:
        m = poller.market_info(con, pos["condition_id"])
    except Exception as e:
        LOGGER.warning("resolution check failed for %s: %s", pos["condition_id"][:12], e)
        return False
    return bool(m and m["closed"] and m["resolved_index"] is not None)


def _mark_for(con, pos, theirs):
    """Best available exit price, or None when there is honestly no price.

    Order matters. Their live mark is best; the order book is next and is what
    covers a position that has vanished from their holdings; our last stored
    mark is a stale third. The entry price is NOT a fallback -- exiting at the
    entry price is not a conservative guess, it is a specific false claim that
    the trade broke even.
    """
    if theirs and theirs.get("curPrice") is not None:
        return float(theirs["curPrice"])
    q = _exit_quote(pos)
    if q is not None:
        return q
    if pos["mark_price"] is not None:
        return float(pos["mark_price"])
    return None


_QCACHE = {}
_QTTL = 30


def _exit_quote(pos):
    """The bid we could actually have hit, read at the moment we notice they left.

    curPrice is a valuation, not an executable price -- selling into it assumes
    a buyer at the midpoint. This is the last exit route whose real cost cannot
    be reconstructed afterwards, so the book is read now or never. Returns None
    on any failure; the booked ledger does not depend on it.
    """
    tok = pos["token_id"]
    now = time.time()
    hit = _QCACHE.get(tok)
    # Both the price decision and the adjusted ledger want this book, within the
    # same moment. Read it once.
    if hit and now - hit[0] < _QTTL:
        return hit[1]
    try:
        q = quotes.for_fill(tok, "SELL")
    except Exception as e:
        LOGGER.warning("exit quote failed for %s: %s", str(tok)[:14], e)
        return None
    px = q["price"] if q else None
    _QCACHE[tok] = (now, px)
    if len(_QCACHE) > 4000:
        _QCACHE.clear()
    return px


def _close(con, pos, price, ts, reason):
    shares = pos["shares"]
    if shares <= EPS:
        return None
    proceeds = shares * price
    pnl = pos["realized_pnl"] + proceeds - pos["cost"]

    bid = _exit_quote(pos)
    r_held = pos["real_shares"] if pos["real_shares"] is not None else shares
    r_exit = bid if bid is not None else price
    r_pnl = (pos["real_realized_pnl"] or 0.0) + r_held * r_exit - pos["cost"]

    con.execute(
        """UPDATE positions SET shares=0, status='closed_sold', closed_ts=?,
                                final_pnl=?, realized_pnl=?, mark_price=?, mark_ts=?,
                                real_shares=0, real_realized_pnl=?, real_final_pnl=?,
                                exit_quote_price=?
           WHERE id=?""",
        (ts, pnl, pnl, price, ts, r_pnl, r_pnl, bid, pos["id"]))
    return {"action": "exited", "position_id": pos["id"], "wallet": pos["wallet"],
            "title": pos["title"], "outcome": pos["outcome"], "price": price,
            "pnl": pnl, "cost": pos["cost"], "entry_price": pos["entry_price"],
            "reason": reason}


def _trim(con, pos, frac, price, ts):
    sold = pos["shares"] * frac
    if sold <= EPS:
        return None
    avg = pos["cost"] / pos["shares"] if pos["shares"] > EPS else price
    basis = sold * avg
    realized = pos["realized_pnl"] + (sold * price - basis)
    shares = pos["shares"] - sold
    cost = max(pos["cost"] - basis, 0.0)

    bid = _exit_quote(pos)
    r_held = pos["real_shares"] if pos["real_shares"] is not None else pos["shares"]
    r_sold = r_held * frac
    r_exit = bid if bid is not None else price
    r_realized = (pos["real_realized_pnl"] or 0.0) + (r_sold * r_exit - basis)

    con.execute(
        """UPDATE positions SET shares=?, cost=?, realized_pnl=?, mark_price=?, mark_ts=?,
                                real_shares=?, real_realized_pnl=?
           WHERE id=?""",
        (shares, cost, realized, price, ts, r_held - r_sold, r_realized, pos["id"]))
    return {"action": "trimmed", "position_id": pos["id"], "wallet": pos["wallet"],
            "title": pos["title"], "outcome": pos["outcome"], "price": price,
            "pnl": sold * price - basis, "frac": frac,
            "remaining_shares": shares, "remaining_cost": cost}


def sync(con, wallets):
    events = []
    for w in wallets:
        try:
            events.extend(sync_wallet(con, w))
        except Exception as e:
            LOGGER.warning("reconcile failed for %s: %s", w[:10], e)
    if events:
        LOGGER.info("reconciliation produced %d event(s)", len(events))
    return events


def unrealized(con):
    """Mark-to-market value of everything still open.

    A position with no usable mark is reported separately rather than being
    valued at cost and quietly counted as break-even.
    """
    rows = con.execute(
        "SELECT shares, cost, mark_price, mark_source FROM positions WHERE status='open'"
    ).fetchall()
    marked_val = marked_cost = 0.0
    unmarked_cost = 0
    n_marked = n_unmarked = 0
    for r in rows:
        if r["mark_price"] is None or r["shares"] <= EPS:
            unmarked_cost += r["cost"] or 0.0
            n_unmarked += 1
            continue
        marked_val += r["shares"] * r["mark_price"]
        marked_cost += r["cost"]
        n_marked += 1
    return {
        "n_marked": n_marked, "n_unmarked": n_unmarked,
        "market_value": marked_val, "cost": marked_cost,
        "unrealized": marked_val - marked_cost,
        "unmarked_cost": unmarked_cost,
    }
