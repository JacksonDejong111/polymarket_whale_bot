"""Paper position accounting.

Mirrors the reconstruction used in the research pipeline so live numbers stay
comparable with the backtest: a position is one wallet's exposure to one outcome
token, built from fills and closed either by selling out or by resolution.

Sizing: paper size = their size * PAPER_SCALE, capped per trade. Keeping their
proportional shape is deliberate -- proportional sizing is what the walk-forward
measured, and flat-sizing every copied trade is a materially different strategy
with a much worse capacity profile at extreme prices.
"""

import re
import time

import config
from pmpaper import competitions, log, quotes, streak

LOGGER = log.get("ledger")
_PROP = re.compile(config.PROP_MARKET, re.I)
EPS = 1e-9


def seen_key(wallet, fill):
    """The data API exposes no fill id and returns the same rows every poll, so
    the key has to be built from the content. Transaction hash alone is not
    enough: one transaction can contain several fills for the same wallet."""
    return "|".join([
        wallet,
        str(fill.get("transactionHash") or ""),
        str(fill.get("asset") or ""),
        str(fill.get("side") or ""),
        f"{float(fill.get('size') or 0):.6f}",
        f"{float(fill.get('price') or 0):.6f}",
        str(fill.get("timestamp") or ""),
    ])


def paper_size(their_usd, price):
    """USD to commit and the shares it buys, after scale and cap."""
    usd = min(their_usd * config.PAPER_SCALE, config.PAPER_MAX_PER_TRADE)
    if usd <= 0 or price <= 0:
        return 0.0, 0.0
    return usd, usd / price


def league_of(fill):
    """Competition, from the market slug. Polymarket encodes it as the prefix."""
    return str(fill.get("slug") or "").split("-")[0].lower()


def is_niche_prop(fill):
    """A prop market on a competition the US venue lists moneyline-only for.

    Copying one measures a trade that could never have been placed. Checked on
    the title rather than the slug because the slug names the competition, not
    the bet type.
    """
    if not config.SKIP_PROPS:
        return False
    if not _PROP.search(str(fill.get("title") or "")):
        return False
    if config.SKIP_PROPS >= 2:
        return True
    return league_of(fill) not in config.MAJOR_LEAGUES


def should_copy(fill):
    """The validated filter. Returns (copy, reason)."""
    try:
        price = float(fill.get("price") or 0)
    except (TypeError, ValueError):
        return False, "unparseable price"
    if price <= 0 or price >= 1:
        return False, f"price {price} outside (0,1)"
    if fill.get("side") == "BUY":
        if is_niche_prop(fill):
            return False, f"prop market ({league_of(fill) or '?'}) — props lose out-of-sample"
        if not (config.ENTRY_MIN <= price <= config.ENTRY_MAX):
            return False, f"entry {price:.3f} outside {config.ENTRY_MIN}-{config.ENTRY_MAX}"
        # Dust floor, entries only. Their tiniest bets underperform and would
        # mirror to a few cents. An exit is always mirrored, however small.
        their_usd = float(fill.get("size") or 0) * price
        if their_usd < config.MIN_THEIR_STAKE:
            return False, f"their stake ${their_usd:.2f} below ${config.MIN_THEIR_STAKE:.0f}"
    return True, ""


def token_exposure(con, token_id, exclude_id=None):
    """Open paper capital in one outcome token across ALL followed wallets."""
    q = "SELECT COALESCE(SUM(cost),0) c FROM positions WHERE token_id=? AND status='open'"
    args = [token_id]
    if exclude_id is not None:
        q += " AND id<>?"
        args.append(exclude_id)
    return con.execute(q, args).fetchone()["c"] or 0.0


def _iso_ts(s):
    if not s:
        return None
    t = str(s).strip().replace("Z", "+00:00")
    if " " in t and "T" not in t:
        t = t.replace(" ", "T", 1)
    if t.endswith("+00"):
        t += ":00"
    import datetime as dt          # only reached on a market's first fill
    try:
        d = dt.datetime.fromisoformat(t)
    except ValueError:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return d.timestamp()


def days_to_settle(con, condition_id, ts):
    """Days from this fill to the market's scheduled end, or None when unknown.

    The market row is cached, so this costs one lookup the first time the bot
    sees a market and nothing afterwards -- a day of staleness is plenty for a
    date that does not move. Unknown means copy: a lookup that fails must never
    be the reason a trade is skipped.

    Imported late on purpose. poller imports this module, so at import time the
    cycle would not resolve.
    """
    if not condition_id:
        return None
    from pmpaper import poller
    try:
        m = poller.market_info(con, condition_id, max_age_s=86400)
    except Exception as e:
        LOGGER.warning("end-date lookup failed for %s: %s", str(condition_id)[:12], e)
        return None
    end = _iso_ts(m["end_date"]) if m else None
    return None if end is None else (end - ts) / 86400.0


def open_position(con, wallet, token_id):
    return con.execute(
        """SELECT * FROM positions WHERE wallet=? AND token_id=? AND status='open'
           ORDER BY id DESC LIMIT 1""", (wallet, token_id)).fetchone()


def apply_fill(con, wallet, fill):
    """Record a fill and update the paper position. Returns a dict describing
    what happened, for the notifier, or None when nothing was copied."""
    key = seen_key(wallet, fill)
    if con.execute("SELECT 1 FROM fills WHERE seen_key=?", (key,)).fetchone():
        return None

    price = float(fill.get("price") or 0)
    their_size = float(fill.get("size") or 0)
    their_usd = their_size * price
    side = fill.get("side")
    token_id = str(fill.get("asset") or "")
    cond = fill.get("conditionId")
    ts = int(fill.get("timestamp") or time.time())
    title = fill.get("title") or ""
    outcome = fill.get("outcome") or ""

    copy, reason = should_copy(fill)
    pos = open_position(con, wallet, token_id)

    # The shadow ledger follows every fill of a tracked position, copied or not,
    # so it is updated before anything below can refuse the copy.
    decision = streak.record(con, wallet, fill, copyable=copy, holding=pos is not None)

    # A sell only matters if we actually mirrored the buy.
    if side == "SELL" and pos is None:
        copy, reason = False, "sell with no mirrored position"

    # A fill first seen long after it happened -- after a feed outage, or in a
    # new wallet's first-run replay -- is not a trade a follower could have made
    # at that price. Booking it at their price would write hindsight into the
    # ledger: the market has often settled by then. It still reached the shadow
    # ledger above, so the bench reads the wallet's full record. A held position
    # they exited meanwhile is closed by reconciliation at a price available now.
    age = time.time() - ts
    if copy and config.MAX_FILL_AGE and age > config.MAX_FILL_AGE:
        copy, reason = False, (f"seen {age / 3600:.1f}h after their fill, too late to "
                               f"have copied it at their price")

    # Every skip rule is decided per position, at its first buy, as the research
    # tested them. An add to a position already held is never refused by them.
    # Ordered cheapest first: the settle window is the only one that can cost a
    # lookup, so it is asked last and only when nothing else has refused.
    if copy and side == "BUY" and pos is None:
        if competitions.skipped(fill.get("slug")):
            copy, reason = False, (f"competition {league_of(fill) or '?'} skipped: the "
                                   f"followed wallets lost money on it")
        elif decision == "benched":
            copy, reason = False, (f"benched: {config.STREAK_SKIP_LOSSES} straight losses, "
                                   f"skipping new positions until a win")
        elif config.MAX_DAYS_TO_SETTLE:
            days = days_to_settle(con, cond, ts)
            if days is not None and days > config.MAX_DAYS_TO_SETTLE:
                copy, reason = False, (f"settles in {days:.0f} days, beyond the "
                                       f"{config.MAX_DAYS_TO_SETTLE}-day window")

    p_usd = p_shares = 0.0
    if copy:
        p_usd, p_shares = paper_size(their_usd, price)
        if p_shares <= 0:
            copy, reason = False, "paper size rounds to zero"

    # Correlated wallets stack the same outcome, and a single wallet adding to a
    # position stacks it too. Trim to the headroom left in this token.
    #
    # The exposure count must INCLUDE the position being added to. Excluding it
    # -- as this did originally -- meant an add only checked other wallets, so a
    # position could grow without limit: one wallet reached $591 against a $500
    # cap by adding once, and lost all of it.
    if copy and side == "BUY" and config.MAX_PER_TOKEN > 0:
        used = token_exposure(con, token_id)
        room = config.MAX_PER_TOKEN - used
        if room <= 0.01:
            copy, reason = False, (f"token already holds ${used:,.2f} of the "
                                   f"${config.MAX_PER_TOKEN:,.0f} cap")
        elif p_usd > room:
            LOGGER.info("trimming %s from $%.2f to $%.2f (token cap)",
                        str(token_id)[:12], p_usd, room)
            p_usd = room
            p_shares = p_usd / price if price > 0 else 0.0
            if p_shares <= 0:
                copy, reason = False, "paper size rounds to zero after token cap"

    # Measure what we could actually have transacted at, right now, while the
    # book still reflects the moment we acted. This is the only chance to
    # collect it. It never affects the position: the ledger continues to book
    # their price so the paper P&L stays comparable with the walk-forward, and
    # the cost of following late is reported separately.
    now = int(time.time())
    q = None
    if copy and now - ts <= config.QUOTE_MAX_LAG:
        try:
            q = quotes.for_fill(token_id, side, usd=p_usd)
        except Exception as e:
            LOGGER.warning("quote failed for %s: %s", str(token_id)[:14], e)

    # Size to the liquidity actually resting, when asked to. Off while paper
    # trading, because it changes which dollars the ledger commits and the forward
    # test has to stay comparable with itself -- but the measurement below records
    # what the book could have absorbed either way, so the cost of size is known
    # before it is ever paid.
    if (copy and config.SIZE_TO_DEPTH and side == "BUY" and q
            and q.get("fillable") is not None and q["fillable"] < p_usd):
        if q["fillable"] < 1.0:
            copy, reason = False, f"book holds only ${q['fillable']:.2f} at any price"
        else:
            LOGGER.info("trimming %s from $%.2f to $%.2f (book depth)",
                        str(token_id)[:12], p_usd, q["fillable"])
            p_usd = q["fillable"]
            p_shares = p_usd / price if price > 0 else 0.0

    con.execute(
        """INSERT INTO fills(seen_key,wallet,tx_hash,condition_id,token_id,outcome,title,
                             side,price,their_size,their_usd,paper_shares,paper_usd,ts,
                             copied,skip_reason,created,
                             quote_price,quote_depth,quote_mid,quote_spread,quote_ts,quote_lag,
                             quote_vwap,quote_fillable,quote_levels)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (key, wallet, fill.get("transactionHash"), cond, token_id, outcome, title,
         side, price, their_size, their_usd, p_shares, p_usd, ts,
         1 if copy else 0, reason, now,
         q["price"] if q else None, q["depth"] if q else None,
         q["mid"] if q else None, q["spread"] if q else None,
         q["ts"] if q else None, (q["ts"] - ts) if q else None,
         q.get("vwap") if q else None, q.get("fillable") if q else None,
         q.get("levels") if q else None))
    if not copy:
        con.commit()
        return None

    # The same dollars at the price actually available buy a different number of
    # shares. That is the entire slippage effect on entry: cost is unchanged,
    # the share count is not. With no quote we assume no slippage, which is the
    # neutral choice, and the report says how much of the book is unadjusted.
    r_shares = p_usd / q["price"] if (q and q.get("price")) else p_shares

    if side == "BUY":
        if pos is None:
            con.execute(
                """INSERT INTO positions(wallet,condition_id,token_id,outcome,title,
                                         shares,cost,cost_basis,entry_price,opened_ts,last_ts,status,
                                         real_shares,quoted_fills,total_fills)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,'open',?,?,1)""",
                (wallet, cond, token_id, outcome, title, p_shares, p_usd, p_usd, price, ts, ts,
                 r_shares, 1 if q else 0))
            con.commit()
            pid = con.execute("SELECT last_insert_rowid() id").fetchone()["id"]
            return {"action": "open", "position_id": pid, "wallet": wallet, "title": title,
                    "outcome": outcome, "price": price, "paper_usd": p_usd,
                    "paper_shares": p_shares, "their_usd": their_usd, "condition_id": cond,
                    "quote_price": q["price"] if q else None, "real_shares": r_shares}
        shares = pos["shares"] + p_shares
        cost = pos["cost"] + p_usd
        con.execute(
            """UPDATE positions SET shares=?, cost=?, cost_basis=COALESCE(cost_basis,0)+?,
                                    entry_price=?, last_ts=?,
                                    real_shares=COALESCE(real_shares,shares)+?,
                                    quoted_fills=COALESCE(quoted_fills,0)+?,
                                    total_fills=COALESCE(total_fills,0)+1
               WHERE id=?""",
            (shares, cost, p_usd, cost / shares if shares > EPS else price, ts,
             r_shares, 1 if q else 0, pos["id"]))
        con.commit()
        return {"action": "add", "position_id": pos["id"], "wallet": wallet, "title": title,
                "outcome": outcome, "price": price, "paper_usd": p_usd,
                "paper_shares": p_shares, "their_usd": their_usd, "condition_id": cond,
                "total_cost": cost, "total_shares": shares,
                "quote_price": q["price"] if q else None, "real_shares": r_shares}

    # SELL: close out up to what we hold, at their price.
    sell_shares = min(p_shares, pos["shares"])
    if sell_shares <= EPS:
        con.commit()
        return None
    avg = pos["cost"] / pos["shares"] if pos["shares"] > EPS else price
    proceeds = sell_shares * price
    basis = sell_shares * avg
    realized = pos["realized_pnl"] + (proceeds - basis)
    shares = pos["shares"] - sell_shares
    cost = max(pos["cost"] - basis, 0.0)
    closed = shares <= EPS

    # Sell the same FRACTION of the adjusted holding, at the bid we could have
    # hit rather than the price they got. Selling the same fraction is what
    # keeps the two ledgers describing the same trade.
    frac = sell_shares / pos["shares"] if pos["shares"] > EPS else 1.0
    r_held = pos["real_shares"] if pos["real_shares"] is not None else pos["shares"]
    r_sold = r_held * frac
    r_exit = q["price"] if (q and q.get("price")) else price
    r_realized = (pos["real_realized_pnl"] or 0.0) + (r_sold * r_exit - basis)
    r_left = r_held - r_sold

    con.execute(
        """UPDATE positions SET shares=?, cost=?, realized_pnl=?, last_ts=?,
                                status=?, closed_ts=?, final_pnl=?,
                                real_shares=?, real_realized_pnl=?, real_final_pnl=?,
                                exit_quote_price=?
           WHERE id=?""",
        (shares, cost, realized, ts,
         "closed_sold" if closed else "open",
         ts if closed else None,
         realized if closed else None,
         r_left, r_realized, r_realized if closed else None,
         r_exit if closed else None,
         pos["id"]))
    con.commit()
    return {"action": "closed_sold" if closed else "trim", "position_id": pos["id"],
            "wallet": wallet, "title": title, "outcome": outcome, "price": price,
            "pnl": (proceeds - basis), "total_pnl": realized, "condition_id": cond,
            "remaining_shares": shares, "basis": basis}


def settle(con, pos, resolved_index, outcome_index, ts):
    """Pay out an open position against its market's resolution."""
    won = (outcome_index is not None and resolved_index is not None
           and outcome_index == resolved_index)
    payout = pos["shares"] * (1.0 if won else 0.0)
    pnl = pos["realized_pnl"] + payout - pos["cost"]

    # Resolution is the one exit with no slippage at all: a winning share
    # redeems for exactly $1.00 and a losing one for nothing, with no book to
    # cross. So the adjusted figure differs only through the share count, and on
    # a loser it does not differ at all -- you lose the same dollars either way.
    r_held = pos["real_shares"] if pos["real_shares"] is not None else pos["shares"]
    r_pnl = (pos["real_realized_pnl"] or 0.0) + r_held * (1.0 if won else 0.0) - pos["cost"]
    con.execute(
        """UPDATE positions SET status='closed_resolved', resolution=?, closed_ts=?,
                                final_pnl=?, shares=0, real_shares=0, real_final_pnl=?
           WHERE id=?""",
        ("WIN" if won else "LOSS", ts, pnl, r_pnl, pos["id"]))
    con.commit()
    return {"action": "resolved", "position_id": pos["id"], "wallet": pos["wallet"],
            "title": pos["title"], "outcome": pos["outcome"], "won": won,
            "pnl": pnl, "cost": pos["cost"], "entry_price": pos["entry_price"],
            "condition_id": pos["condition_id"]}


def adjusted(con, since_ts=None):
    """Realised P&L after measured slippage, beside the booked figure.

    Same trades, same dollars committed, same exits -- the only differences are
    the share counts those dollars actually bought and the prices those shares
    could actually have been sold at. Positions with no quote carry no
    adjustment, so `coverage` is what says how much of this is measured rather
    than assumed.
    """
    q = """SELECT final_pnl, real_final_pnl, cost_basis, cost, resolution, status,
                  quoted_fills, total_fills
           FROM positions WHERE final_pnl IS NOT NULL"""
    args = []
    if since_ts is not None:
        q += " AND closed_ts >= ?"
        args.append(since_ts)
    rows = con.execute(q, args).fetchall()
    if not rows:
        return {"n": 0, "booked": 0.0, "real": 0.0, "drag": 0.0, "coverage": None}

    booked = sum(r["final_pnl"] for r in rows)
    # A position closed before this measurement existed has no adjusted figure;
    # counting it as zero would understate the drag, so fall back to its booked
    # P&L and let coverage disclose it.
    real = sum(r["real_final_pnl"] if r["real_final_pnl"] is not None else r["final_pnl"]
               for r in rows)
    qf = sum(r["quoted_fills"] or 0 for r in rows)
    tf = sum(r["total_fills"] or 0 for r in rows)
    staked = sum((r["cost_basis"] if r["cost_basis"] else r["cost"]) or 0 for r in rows)
    return {
        "n": len(rows), "booked": booked, "real": real, "drag": booked - real,
        "staked": staked,
        "booked_ret": (booked / staked) if staked > 1 else None,
        "real_ret": (real / staked) if staked > 1 else None,
        "coverage": (qf / tf) if tf else None,
        "n_adjusted": sum(1 for r in rows if r["real_final_pnl"] is not None),
    }


def totals(con, since_ts=None):
    """Realized P&L, open exposure, and win rate. `since_ts` scopes the realized
    figure to a day for the daily report."""
    q = "SELECT final_pnl, resolution, status, closed_ts FROM positions WHERE final_pnl IS NOT NULL"
    args = []
    if since_ts is not None:
        q += " AND closed_ts >= ?"
        args.append(since_ts)
    rows = con.execute(q, args).fetchall()
    realized = sum(r["final_pnl"] for r in rows)
    wins = sum(1 for r in rows if r["final_pnl"] > 0)
    o = con.execute(
        "SELECT COUNT(*) n, SUM(cost) c FROM positions WHERE status='open'").fetchone()
    return {
        "realized": realized,
        "closed_count": len(rows),
        "wins": wins,
        "losses": len(rows) - wins,
        "win_rate": (wins / len(rows)) if rows else None,
        "open_count": o["n"] or 0,
        "open_cost": o["c"] or 0.0,
    }
