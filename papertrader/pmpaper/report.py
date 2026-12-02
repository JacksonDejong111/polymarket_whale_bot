"""The daily digest."""

import datetime as dt
import time

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

import config
from pmpaper import (competitions, ledger, log, names, notify, quotes, reconcile, streak,
                     tripwire)

LOGGER = log.get("report")


def tz():
    if ZoneInfo is None:
        return dt.timezone.utc
    try:
        return ZoneInfo(config.REPORT_TZ)
    except Exception:
        LOGGER.warning("unknown timezone %s, using UTC", config.REPORT_TZ)
        return dt.timezone.utc


def local_now():
    return dt.datetime.now(tz())


def day_bounds(when=None):
    """Start/end unix timestamps of the local day containing `when`."""
    z = tz()
    now = when or dt.datetime.now(z)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return int(start.timestamp()), int((start + dt.timedelta(days=1)).timestamp())


def due(con):
    """True when today's report is unsent and the local hour has arrived."""
    now = local_now()
    if now.hour < config.REPORT_HOUR:
        return False
    day = now.strftime("%Y-%m-%d")
    return con.execute("SELECT 1 FROM reports WHERE day=?", (day,)).fetchone() is None


def mark_sent(con, body):
    day = local_now().strftime("%Y-%m-%d")
    con.execute("INSERT OR REPLACE INTO reports(day,sent_ts,body) VALUES (?,?,?)",
                (day, int(time.time()), body))
    con.commit()


MIN_WR_N = 5


def _wr(wins, closed):
    """W/L, with a percentage only when there are enough settlements for one to
    mean anything. Four settled trades produce a 'win rate' of 0, 25, 50, 75 or
    100 and none of those numbers carry information."""
    if not closed:
        return "no settled trades"
    losses = closed - wins
    s = f"{wins}W/{losses}L"
    if closed >= MIN_WR_N:
        return f"{s} ({wins / closed:.0%})"
    return f"{s} (n too small for a rate)"


def by_wallet(con, d0, d1):
    """P&L and win rate per followed wallet, for the day and since inception."""
    rows = con.execute(
        """SELECT wallet,
                  SUM(CASE WHEN final_pnl IS NOT NULL THEN final_pnl ELSE 0 END) pnl,
                  SUM(CASE WHEN final_pnl IS NOT NULL THEN 1 ELSE 0 END) closed,
                  SUM(CASE WHEN final_pnl > 0 THEN 1 ELSE 0 END) wins,
                  SUM(CASE WHEN final_pnl IS NOT NULL AND closed_ts>=? AND closed_ts<?
                           THEN final_pnl ELSE 0 END) d_pnl,
                  SUM(CASE WHEN final_pnl IS NOT NULL AND closed_ts>=? AND closed_ts<?
                           THEN 1 ELSE 0 END) d_closed,
                  SUM(CASE WHEN final_pnl > 0 AND closed_ts>=? AND closed_ts<?
                           THEN 1 ELSE 0 END) d_wins,
                  SUM(CASE WHEN opened_ts>=? AND opened_ts<? THEN 1 ELSE 0 END) d_opened,
                  SUM(CASE WHEN status='open' THEN 1 ELSE 0 END) open_n,
                  SUM(CASE WHEN status='open' THEN cost ELSE 0 END) open_cost
           FROM positions GROUP BY wallet""",
        (d0, d1) * 4).fetchall()
    by = {r["wallet"].lower(): r for r in rows}

    tracked = [w.lower() for w in config.wallets()]
    # A wallet with nothing yet is still worth a line: silence from a followed
    # wallet is information, and its absence would read as an omission.
    order = list(by) + [w for w in tracked if w not in by]
    if not order:
        return []

    def rank(w):
        # Followed and active first, best P&L at the top; then followed but
        # quiet; then wallets a rebalance dropped, which are only still here
        # because they hold or held positions.
        if w not in tracked:
            return (2, 0.0)
        if w not in by:
            return (1, 0.0)
        return (0, -by[w]["pnl"])

    order.sort(key=rank)

    L = ["<b>By wallet</b>"]
    for w in order:
        r = by.get(w)
        mark = "" if w in tracked else " <i>(no longer followed)</i>"
        if w in tracked and config.STREAK_SKIP_LOSSES and streak.benched(con, w):
            mark = " 🧊 <i>benched</i>"
        L.append(f"{names.tag(w)}{mark}")
        if r is None:
            L.append("   <i>no copied trades yet</i>")
            continue
        L.append(f"   today {notify.money(r['d_pnl'])} · {_wr(r['d_wins'], r['d_closed'])}"
                 + (f" · {r['d_opened']} new" if r["d_opened"] else ""))
        L.append(f"   all   {notify.money(r['pnl'])} · {_wr(r['wins'], r['closed'])}"
                 + (f" · {r['open_n']} open ${r['open_cost']:,.0f}" if r["open_n"] else ""))
    L.append(f"<i>Win rates are suppressed below {MIN_WR_N} settled trades. "
             f"Open positions are excluded from both P&amp;L figures.</i>")
    L.append("")
    return L


def rules_block(con, d0, d1):
    """What the two skip rules are doing. Without this, a skipped trade looks
    exactly like a wallet that simply did not trade."""
    if not (config.SKIP_LOSING_COMPETITIONS or config.STREAK_SKIP_LOSSES):
        return []
    L = ["<b>Skip rules</b>"]
    if config.SKIP_LOSING_COMPETITIONS:
        comps = competitions.current()
        L.append("  Competitions skipped: " + (notify.esc(", ".join(comps)) if comps else "none"))
    if config.STREAK_SKIP_LOSSES:
        benched = [names.tag(w) for w in config.wallets() if streak.benched(con, w)]
        L.append(f"  Benched after {config.STREAK_SKIP_LOSSES} straight losses: "
                 + (", ".join(benched) if benched else "nobody"))
    if config.MAX_DAYS_TO_SETTLE:
        L.append(f"  Skipping markets that settle more than {config.MAX_DAYS_TO_SETTLE} "
                 f"days out")
    c = con.execute(
        """SELECT SUM(CASE WHEN skip_reason LIKE 'competition %' THEN 1 ELSE 0 END) comp,
                  SUM(CASE WHEN skip_reason LIKE 'benched%' THEN 1 ELSE 0 END) bench,
                  SUM(CASE WHEN skip_reason LIKE 'settles in%' THEN 1 ELSE 0 END) slow
           FROM fills WHERE ts>=? AND ts<?""", (d0, d1)).fetchone()
    L.append(f"  Fills skipped today: {c['comp'] or 0} by competition, "
             f"{c['bench'] or 0} by the bench, {c['slow'] or 0} settling too far out")
    if config.STREAK_SKIP_LOSSES:
        n = con.execute("SELECT COUNT(*) n FROM shadow WHERE status='open'").fetchone()["n"]
        L.append(f"  <i>{n} of their open positions are tracked for the bench, "
                 f"copied or not.</i>")
    L.append("")
    return L


def slippage_block(con):
    """The measured cost of following late and crossing the spread.

    Kept out of the P&L above on purpose. The ledger books their price so the
    paper result stays comparable with the walk-forward that justified this
    strategy; this section is what you subtract from it to get a number you
    could actually have earned.
    """
    s = quotes.summary(con)
    a = ledger.adjusted(con)
    if not s.get("n") and not a["n"]:
        if s.get("n_total"):
            return ["<b>Slippage</b>",
                    f"  <i>No quotes captured yet on {s['n_total']} copied buys.</i>", ""]
        return []

    L = ["<b>Slippage</b> <i>(measured, not modelled)</i>"]
    if s.get("n"):
        L.append(f"  Median {s['median_cents']:+.2f}¢ vs their fill · "
                 f"{s['worse']} worse / {s['better']} better of {s['n']}")
        if s["median_lag"] is not None:
            L.append(f"  Median delay behind them: {s['median_lag']}s")
        sf = s["shortfall"]
        L.append(f"  Same dollars bought <b>{abs(sf):.2%} {'fewer' if sf > 0 else 'more'} "
                 f"shares</b> ({s['shares_booked']:,.0f} booked vs "
                 f"{s['shares_real']:,.0f} achievable)")
        # Payout is linear in shares, so the share shortfall is exactly the
        # factor by which every winning payout shrinks.
        L.append(f"  <i>Scales gross winnings by {1 - sf:.4f}.</i>")
        if s["thin"]:
            L.append(f"  ⚠️ {s['thin']} fill(s) were larger than the top of book — "
                     f"real cost there is worse than shown")
        if s["n"] < s["n_total"]:
            L.append(f"  <i>{s['n']} of {s['n_total']} copied buys quoted; the rest were seen "
                     f"too late to price honestly.</i>")
    elif s.get("n_total"):
        L.append(f"  <i>No entry quotes yet on {s['n_total']} copied buys — "
                 f"fills copied before slippage tracking started.</i>")

    if a["n"]:
        L.append("")
        L.append(f"  <b>Realised P&amp;L after slippage: {notify.money(a['real'])}</b> "
                 f"(booked {notify.money(a['booked'])})")
        if a["booked_ret"] is not None:
            L.append(f"  Per dollar deployed: {notify.pct(a['real_ret'])} "
                     f"vs {notify.pct(a['booked_ret'])} booked")
        L.append(f"  Cost of following: {notify.money(-a['drag'])} over {a['n']} settled")
        # Both gaps push the same way -- an unmeasured fill is counted at zero
        # slippage -- so the drag above is a floor, never an overstatement.
        if a["n_adjusted"] < a["n"]:
            L.append(f"  <i>{a['n'] - a['n_adjusted']} of {a['n']} settled positions predate "
                     f"slippage tracking and are counted at zero cost.</i>")
        if a["coverage"] is not None and a["coverage"] < 0.999:
            L.append(f"  <i>{a['coverage']:.0%} of tracked entry fills carry a quote; the rest "
                     f"are counted at zero slippage too.</i>")
        if a["n_adjusted"] < a["n"] or (a["coverage"] or 1) < 0.999:
            L.append("  <i>Both gaps understate the cost, so treat it as a floor.</i>")
    L.append("")
    return L


def capacity_block(con):
    """What the order book could actually have absorbed.

    The ledger fills every copy in full at their price, however thin the market,
    so this is the one cost paper trading can never show by itself. It is the
    number to read before any real money: if the book routinely cannot take the
    stake, the backtest's returns are not reachable at that size.
    """
    c = quotes.capacity(con)
    if not c.get("n"):
        return []
    L = ["<b>Capacity</b> <i>(what the book could take, measured)</i>"]
    L.append(f"  {c['short_n']} of {c['n']} copied buys were bigger than the book at any price")
    if c["staked"] > 0:
        L.append(f"  Of ${c['staked']:,.2f} staked, ${c['fillable']:,.2f} was actually fillable"
                 f" ({c['fillable'] / c['staked']:.1%})")
    if c["short_usd"] > 0.005:
        L.append(f"  Shortfall: <b>{notify.money(-c['short_usd'])}</b> of stake with nothing "
                 f"resting behind it")
    if c["median_premium"] is not None:
        L.append(f"  Walking the book costs a median {c['median_premium']:+.2%} over the best "
                 f"price, worst {c['worst_premium']:+.1%}")
        L.append(f"  <i>Median fill takes {c['median_levels']} level(s) of the book. Sizing to "
                 f"depth is off while paper trading; this is what it would bind on.</i>")
    L.append("")
    return L


def build(con):
    d0, d1 = day_bounds()
    day = local_now().strftime("%Y-%m-%d")
    allt = ledger.totals(con)
    today = ledger.totals(con, since_ts=d0)

    opened = con.execute(
        "SELECT COUNT(*) n, SUM(cost) c FROM positions WHERE opened_ts>=? AND opened_ts<?",
        (d0, d1)).fetchone()
    fills_today = con.execute(
        "SELECT COUNT(*) n, SUM(copied) c FROM fills WHERE ts>=? AND ts<?", (d0, d1)).fetchone()

    L = []
    L.append(f"<b>📊 Paper trading report — {day}</b>")
    L.append(f"<i>{len(config.wallets())} wallets · entry band "
             f"{config.ENTRY_MIN:.2f}–{config.ENTRY_MAX:.2f} · "
             f"{config.PAPER_SCALE:.1%} of their size, ${config.PAPER_MAX_PER_TRADE:,.0f} cap</i>")
    L.append("")

    L.append("<b>Today</b>")
    L.append(f"  Realised P&amp;L: <b>{notify.money(today['realized'])}</b>")
    L.append(f"  Settled: {_wr(today['wins'], today['closed_count'])}")
    L.append(f"  New positions: {opened['n'] or 0} (${opened['c'] or 0:,.2f} staked)")
    L.append(f"  Fills seen: {fills_today['n'] or 0}, copied {fills_today['c'] or 0}")
    L.append("")

    L.append("<b>Since inception</b>")
    L.append(f"  Total realised P&amp;L: <b>{notify.money(allt['realized'])}</b>")
    L.append(f"  Settled: {_wr(allt['wins'], allt['closed_count'])}")

    # Open positions marked to market. Without this the long-dated crypto and
    # politics futures sit at cost for months and the bot looks stalled, when in
    # fact ~92% of copied capital resolves inside a day and the standing open set
    # is just the slow tail.
    mtm = reconcile.unrealized(con)
    L.append(f"  Open: {allt['open_count']} positions, ${allt['open_cost']:,.2f} at cost")
    if mtm["n_marked"]:
        L.append(f"  Marked to market: ${mtm['market_value']:,.2f} "
                 f"→ unrealised <b>{notify.money(mtm['unrealized'])}</b>")
    if mtm["n_unmarked"]:
        L.append(f"  <i>{mtm['n_unmarked']} position(s), ${mtm['unmarked_cost']:,.2f}, "
                 f"have no live mark yet — excluded from the figure above</i>")
    total = allt["realized"] + mtm["unrealized"]
    L.append(f"  <b>Total incl. unrealised: {notify.money(total)}</b>")
    bank = config.PAPER_BANKROLL
    if bank:
        L.append(f"  Return on ${bank:,.0f} bankroll: <b>{notify.pct(allt['realized'] / bank)}</b>")
    # cost_basis, not cost: a sold-out position has had its `cost` drawn down to
    # zero, so summing that gives a denominator near zero and a nonsense percent.
    staked = con.execute(
        "SELECT SUM(COALESCE(cost_basis, cost)) c FROM positions WHERE final_pnl IS NOT NULL"
    ).fetchone()["c"] or 0
    if staked > 1.0:
        L.append(f"  Return on capital deployed (${staked:,.2f}): "
                 f"<b>{notify.pct(allt['realized'] / staked)}</b>")
    L.append("")

    L.extend(by_wallet(con, d0, d1))
    L.extend(rules_block(con, d0, d1))
    L.extend(slippage_block(con))
    L.extend(capacity_block(con))
    L.extend(tripwire.block(con))

    best = con.execute(
        """SELECT title, outcome, final_pnl FROM positions
           WHERE closed_ts>=? AND closed_ts<? AND final_pnl > 0
           ORDER BY final_pnl DESC LIMIT 3""", (d0, d1)).fetchall()
    worst = con.execute(
        """SELECT title, outcome, final_pnl FROM positions
           WHERE closed_ts>=? AND closed_ts<? AND final_pnl < 0
           ORDER BY final_pnl ASC LIMIT 3""", (d0, d1)).fetchall()
    if best:
        L.append("<b>Today's best</b>")
        for r in best:
            L.append(f"  {notify.money(r['final_pnl'])} · {notify.esc((r['title'] or '')[:58])}")
    if worst:
        L.append("<b>Today's worst</b>")
        for r in worst:
            L.append(f"  {notify.money(r['final_pnl'])} · {notify.esc((r['title'] or '')[:58])}")
    if best or worst:
        L.append("")

    # Long-dated positions get their own section. They are the reason the open
    # set looks stuck: sports and "other" settle in hours, but the crypto and
    # politics futures run for months and simply accumulate.
    cutoff = int(time.time()) - config.LONG_DATED_DAYS * 86400
    longd = con.execute(
        """SELECT title, outcome, cost, shares, mark_price, opened_ts, end_date
           FROM positions WHERE status='open' AND opened_ts <= ?
           ORDER BY cost DESC LIMIT 8""", (cutoff,)).fetchall()
    n_long = con.execute(
        "SELECT COUNT(*) n, SUM(cost) c FROM positions WHERE status='open' AND opened_ts <= ?",
        (cutoff,)).fetchone()
    if n_long["n"]:
        L.append(f"<b>Held over {config.LONG_DATED_DAYS} days</b> "
                 f"({n_long['n']} positions, ${n_long['c'] or 0:,.2f})")
        now = int(time.time())
        for r in longd:
            age = (now - (r["opened_ts"] or now)) / 86400.0
            if r["mark_price"] is not None and r["shares"]:
                pl = r["shares"] * r["mark_price"] - r["cost"]
                mk = f" · mark {r['mark_price']:.2f} ({notify.money(pl)})"
            else:
                mk = " · no mark"
            ends = f" · ends {str(r['end_date'])[:10]}" if r["end_date"] else ""
            L.append(f"  {age:.0f}d · ${r['cost']:,.0f}{mk}{ends}")
            L.append(f"     {notify.esc((r['title'] or '')[:56])}")
        L.append("")

    fresh = con.execute(
        """SELECT p.cost, COALESCE(p.end_date, m.end_date) end_date
           FROM positions p LEFT JOIN markets m ON m.condition_id=p.condition_id
           WHERE p.status='open' AND p.opened_ts > ?""", (cutoff,)).fetchall()
    if fresh:
        now = int(time.time())
        ends = [ledger._iso_ts(r["end_date"]) for r in fresh]
        due = sum(1 for e in ends if e is not None and e <= now)
        soon = sum(1 for e in ends if e is not None and now < e <= now + 86400)
        later = sum(1 for e in ends if e is not None and e > now + 86400)
        parts = [f"{due} past their scheduled end, awaiting a result" if due else "",
                 f"{soon} due within a day" if soon else "",
                 f"{later} due later" if later else "",
                 f"{len(ends) - due - soon - later} with no end date on file"
                 if len(ends) > due + soon + later else ""]
        L.append(f"<i>{len(fresh)} newer open position(s), "
                 f"${sum(r['cost'] or 0 for r in fresh):,.2f}: "
                 + "; ".join(p for p in parts if p) + ".</i>")
        L.append("")

    errs = con.execute(
        "SELECT COUNT(*) n FROM events WHERE kind='error' AND ts>=?", (d0,)).fetchone()["n"]
    if errs:
        L.append(f"⚠️ {errs} errors logged today — check the service log.")
    L.append("<i>Paper trading. No orders were placed.</i>")
    return "\n".join(L)


def maybe_send(con, force=False):
    if not force and not due(con):
        return False
    body = build(con)
    if notify.send(body):
        mark_sent(con, body)
        LOGGER.info("daily report sent")
        return True
    LOGGER.error("daily report could not be delivered; will retry next cycle")
    return False
