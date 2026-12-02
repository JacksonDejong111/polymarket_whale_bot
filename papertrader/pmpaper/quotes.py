"""What price we could actually have got, recorded at the moment we copy.

The ledger books a mirrored entry at the whale's fill price. That keeps the
paper P&L comparable with the walk-forward, but it quietly assumes three things
that are not true: that we saw the fill instantly, that we could transact at
their price, and that the size we wanted was there to take. In reality the bot is
up to POLL_SECONDS behind, has to cross the spread, and on a thin book is bigger
than everything resting at the best price.

This module measures all three. The first two show up as the gap between their
price and the best price on our side. The third needs the whole book: a $1,000
order into $200 of resting size pays the best price for $200 of it and worse
prices for the rest, which is why the book is walked rather than peeked at. On the
live ledger's first 140 quoted buys, 24 were already larger than the entire top
level at $500 stakes.

The measurement only works forward -- a book read tomorrow says nothing about what
was resting today -- so a fill copied without a quote is a hole that cannot be
filled in later.

Nothing here may fail loudly. A quote is a measurement, not part of the
accounting: losing one must never cost a fill or break a notification.
"""

import time
import urllib.error

import config
from pmpaper import http, log

LOGGER = log.get("quotes")


def _levels(raw, side):
    """Book levels as (price, size), best price first.

    Polymarket returns bids ascending and asks descending, so the best of each is
    the last element -- but relying on that would break silently if the ordering
    ever changed, and a slippage number that is quietly wrong is worse than no
    number. Sort explicitly.
    """
    out = []
    for lv in raw or []:
        try:
            p, s = float(lv["price"]), float(lv.get("size") or 0)
        except (TypeError, ValueError, KeyError):
            continue
        if p <= 0 or p >= 1 or s <= 0:
            continue
        out.append((p, s))
    out.sort(key=(lambda x: -x[0]) if side == "bid" else (lambda x: x[0]))
    return out


def walk(levels, usd):
    """What `usd` would really cost, taken from the best price outwards.

    Returns the volume-weighted price, the dollars the resting orders could
    actually absorb, and how many levels that took. `fillable` below `usd` is the
    honest statement that the book was not deep enough for the order.
    """
    spent = shares = 0.0
    used = 0
    for p, s in levels:
        take = min(p * s, usd - spent)
        if take <= 0:
            break
        spent += take
        shares += take / p
        used += 1
        if spent >= usd - 1e-9:
            break
    if shares <= 0:
        return None, 0.0, 0
    return spent / shares, spent, used


def fetch(token_id):
    """The book for one token. Returns None rather than raising."""
    if not config.QUOTE_ON_COPY or not token_id:
        return None
    try:
        d = http.get_json(f"{config.CLOB_API}/book", {"token_id": str(token_id)},
                          rate_key="clob", per_sec=config.CLOB_RATE_PER_SEC,
                          retries=1, timeout=config.QUOTE_TIMEOUT)
    except urllib.error.HTTPError as e:
        # 404 means the token has no book -- normally a market that has already
        # resolved. Expected, not a fault, and not worth a warning every cycle.
        if e.code == 404:
            LOGGER.debug("no book for %s (resolved?)", str(token_id)[:14])
        else:
            LOGGER.warning("book fetch failed for %s: HTTP %s", str(token_id)[:14], e.code)
        return None
    except Exception as e:
        LOGGER.warning("book fetch failed for %s: %s", str(token_id)[:14], e)
        return None
    if not isinstance(d, dict):
        return None
    bids = _levels(d.get("bids"), "bid")
    asks = _levels(d.get("asks"), "ask")
    if not bids and not asks:
        return None
    bid = bids[0] if bids else None
    ask = asks[0] if asks else None
    mid = (bid[0] + ask[0]) / 2 if bid and ask else (bid or ask)[0]
    return {"bid": bid[0] if bid else None, "bid_size": bid[1] if bid else None,
            "ask": ask[0] if ask else None, "ask_size": ask[1] if ask else None,
            "bids": bids, "asks": asks, "mid": mid, "ts": int(time.time())}


def for_fill(token_id, side, usd=None):
    """The price WE would transact at to follow this fill, and the depth there.

    Following a BUY means lifting the ask; following a SELL means hitting the
    bid. Getting this backwards would report the spread as a gain.

    With `usd`, the whole book is walked as well, which is what says whether the
    size was actually available at that price or only the first slice of it.
    """
    q = fetch(token_id)
    if not q:
        return None
    if side == "BUY":
        px, depth, levels = q["ask"], q["ask_size"], q["asks"]
    else:
        px, depth, levels = q["bid"], q["bid_size"], q["bids"]
    if px is None:
        return None
    out = {"price": px, "depth": depth, "mid": q["mid"], "ts": q["ts"],
           "spread": (q["ask"] - q["bid"]) if (q["ask"] and q["bid"]) else None,
           "vwap": None, "fillable": None, "levels": None}
    if usd and usd > 0:
        vwap, fillable, used = walk(levels, usd)
        out.update(vwap=vwap, fillable=fillable, levels=used)
    return out


def summary(con, since_ts=None, until_ts=None):
    """Aggregate the measured cost of following late and crossing the spread.

    Reported as a share shortfall, because that is the honest unit. Committing
    the same dollars at a worse price buys proportionally fewer shares, and the
    payout is linear in shares -- so losing 3% of your shares scales down every
    winning payout by 3%.
    """
    q = """SELECT price, quote_price, quote_depth, paper_usd, quote_lag
           FROM fills WHERE copied=1 AND side='BUY' AND quote_price IS NOT NULL
             AND price > 0 AND quote_price > 0 AND paper_usd > 0"""
    args = []
    if since_ts is not None:
        q += " AND ts >= ?"
        args.append(since_ts)
    if until_ts is not None:
        q += " AND ts < ?"
        args.append(until_ts)
    rows = con.execute(q, args).fetchall()

    n_total = con.execute(
        "SELECT COUNT(*) c FROM fills WHERE copied=1 AND side='BUY'"
        + (" AND ts >= ?" if since_ts is not None else ""),
        ([since_ts] if since_ts is not None else [])).fetchone()["c"]
    if not rows:
        return {"n": 0, "n_total": n_total}

    booked = sum(r["paper_usd"] / r["price"] for r in rows)
    real = sum(r["paper_usd"] / r["quote_price"] for r in rows)
    usd = sum(r["paper_usd"] for r in rows)
    diffs = sorted(r["quote_price"] - r["price"] for r in rows)
    lags = sorted(r["quote_lag"] for r in rows if r["quote_lag"] is not None)
    thin = sum(1 for r in rows
               if r["quote_depth"] is not None
               and r["quote_depth"] < r["paper_usd"] / r["quote_price"])
    return {
        "n": len(rows), "n_total": n_total, "usd": usd,
        "shares_booked": booked, "shares_real": real,
        "shortfall": (booked - real) / booked if booked else None,
        "median_cents": diffs[len(diffs) // 2] * 100,
        "mean_cents": sum(diffs) / len(diffs) * 100,
        "worse": sum(1 for d in diffs if d > 0),
        "better": sum(1 for d in diffs if d < 0),
        "median_lag": lags[len(lags) // 2] if lags else None,
        "thin": thin,
    }


def capacity(con, since_ts=None):
    """How much of what we staked the book could actually have absorbed.

    Paper trading cannot show this cost -- the ledger books their price and fills
    in full regardless -- so it has to be measured directly or it is invisible
    until real money hits a thin market.
    """
    q = """SELECT paper_usd, quote_fillable, quote_vwap, quote_price, quote_levels
           FROM fills WHERE copied=1 AND side='BUY' AND quote_fillable IS NOT NULL
             AND paper_usd > 0"""
    args = []
    if since_ts is not None:
        q += " AND ts >= ?"
        args.append(since_ts)
    rows = con.execute(q, args).fetchall()
    if not rows:
        return {"n": 0}
    staked = sum(r["paper_usd"] for r in rows)
    fillable = sum(min(r["quote_fillable"], r["paper_usd"]) for r in rows)
    short = [r for r in rows if r["quote_fillable"] < r["paper_usd"] - 0.01]
    prem = sorted((r["quote_vwap"] / r["quote_price"] - 1.0) for r in rows
                  if r["quote_vwap"] and r["quote_price"])
    return {
        "n": len(rows), "staked": staked, "fillable": fillable,
        "short_n": len(short),
        "short_usd": sum(r["paper_usd"] - r["quote_fillable"] for r in short),
        "median_premium": prem[len(prem) // 2] if prem else None,
        "worst_premium": prem[-1] if prem else None,
        "median_levels": sorted(r["quote_levels"] or 0 for r in rows)[len(rows) // 2],
    }
