"""The stop rules, decided in advance and checked every day.

"It stopped working" needs a number chosen while nothing is going wrong, because
the moment to use it is the moment judgement is worst. Each threshold below sits
outside the range the research produced, so crossing one means the live result has
left the distribution the strategy was validated on -- not that a week went badly.

  fold return     the worst 61-day fold at the recommended configuration was
                  -1.95% per dollar. Below -5% is outside anything six schedules
                  produced.
  after slippage  the same fold return with the measured cost of following
                  applied (ledger.adjusted), against the same limit. The fold
                  and slippage rules can BOTH pass while this one fails: the
                  slippage limit is calibrated against the research edge of
                  about 10.7% per dollar, so it only bites while booked returns
                  arrive near research. Once booked returns go negative,
                  subtracting the drag is the honest number -- it is what an
                  account following these fills would actually have earned.
  drawdown        peak-to-trough of realised P&L against the bankroll. The
                  backtest's worst 61 days at bot sizing was about -$3,600 on a
                  $10,000 bankroll, so 15% is roughly half again as bad.
  slippage        the share shortfall. The edge at bot sizing is about 10.7% per
                  dollar, so 8% leaves almost nothing and 10% is break-even.
  concentration   one wallet's share of what was staked. The research runs at
                  about a third at ten wallets; 60% means the book has quietly
                  become a bet on one trader.

Nothing here halts the bot. A paper bot has nothing to halt, and with real money
the decision to stop belongs to a person -- this is the alarm, not the switch.
"""

import time

import config
from pmpaper import ledger, log, names, notify, quotes

LOGGER = log.get("tripwire")
FOLD_DAYS = 61


def _fold(con, now=None):
    """Return per dollar over the trailing 61 days of settled trades."""
    now = now or int(time.time())
    r = con.execute(
        """SELECT SUM(final_pnl) pnl, SUM(COALESCE(cost_basis, cost)) staked, COUNT(*) n
           FROM positions WHERE final_pnl IS NOT NULL AND closed_ts >= ?""",
        (now - FOLD_DAYS * 86400,)).fetchone()
    if not r or not r["staked"] or r["staked"] < 1:
        return None, 0
    return r["pnl"] / r["staked"], r["n"]


def _drawdown(con):
    """Deepest peak-to-trough fall in realised P&L over the ledger's life, and
    how far below its peak the ledger sits now. The rule judges the deepest; the
    current one is shown beside it so a recovered fall is not read as live."""
    rows = con.execute(
        """SELECT final_pnl FROM positions WHERE final_pnl IS NOT NULL
           ORDER BY closed_ts""").fetchall()
    run = peak = worst = 0.0
    for r in rows:
        run += r["final_pnl"]
        peak = max(peak, run)
        worst = min(worst, run - peak)
    return worst, run - peak


def _concentration(con, now=None):
    now = now or int(time.time())
    rows = con.execute(
        """SELECT wallet, SUM(COALESCE(cost_basis, cost)) staked FROM positions
           WHERE opened_ts >= ? GROUP BY wallet""",
        (now - FOLD_DAYS * 86400,)).fetchall()
    total = sum(r["staked"] or 0 for r in rows)
    if total < 1:
        return None, None
    top = max(rows, key=lambda r: r["staked"] or 0)
    return (top["staked"] or 0) / total, top["wallet"]


def check(con):
    """Every tripwire, with its current reading. `breached` is None when there is
    not yet enough settled history to say anything."""
    out = []

    ret, n = _fold(con)
    out.append({
        "name": f"return per dollar, last {FOLD_DAYS} days",
        "value": f"{100 * ret:+.2f}% on {n} settled" if ret is not None else "no settled trades",
        "breached": (ret is not None and n >= 20 and ret < config.TRIPWIRE_FOLD_RETURN),
        "limit": f"{100 * config.TRIPWIRE_FOLD_RETURN:+.0f}%",
        "thin": ret is None or n < 20,
    })

    a = ledger.adjusted(con, (int(time.time()) - FOLD_DAYS * 86400))
    real = a.get("real_ret")
    out.append({
        "name": "... the same, after measured slippage",
        "value": f"{100 * real:+.2f}% on {a['n']} settled" if real is not None else "not measured yet",
        "breached": bool(real is not None and a["n"] >= 20 and real < config.TRIPWIRE_FOLD_RETURN),
        "limit": f"{100 * config.TRIPWIRE_FOLD_RETURN:+.0f}%",
        "thin": real is None or a["n"] < 20,
    })

    dd, now_dd = _drawdown(con)
    bank = config.PAPER_BANKROLL or 0
    out.append({
        "name": "deepest drawdown from peak",
        "value": notify.money(dd) + (f" ({abs(dd) / bank:.1%} of bankroll)" if bank else "")
                 + f"; now {notify.money(now_dd)} from the peak",
        "breached": bool(bank and abs(dd) / bank > config.TRIPWIRE_DRAWDOWN),
        "limit": f"{config.TRIPWIRE_DRAWDOWN:.0%} of bankroll",
        "thin": not bank,
    })

    s = quotes.summary(con)
    sf = s.get("shortfall")
    out.append({
        "name": "slippage, share shortfall",
        "value": f"{sf:.2%} on {s.get('n', 0)} quoted buys" if sf is not None else "not measured yet",
        "breached": bool(sf is not None and s.get("n", 0) >= 30 and sf > config.TRIPWIRE_SLIPPAGE),
        "limit": f"{config.TRIPWIRE_SLIPPAGE:.0%}",
        "thin": sf is None or s.get("n", 0) < 30,
    })

    share, who = _concentration(con)
    out.append({
        "name": "largest wallet's share of stake",
        "value": f"{share:.0%} ({names.label(who)})" if share is not None else "nothing staked yet",
        "breached": bool(share is not None and share > config.TRIPWIRE_CONCENTRATION),
        "limit": f"{config.TRIPWIRE_CONCENTRATION:.0%}",
        "thin": share is None,
    })
    return out


def block(con):
    """The daily report's health section."""
    rows = check(con)
    hit = [r for r in rows if r["breached"]]
    L = ["<b>Stop rules</b>" + ("  ⚠️ <b>BREACHED</b>" if hit else "")]
    for r in rows:
        mark = "⚠️ " if r["breached"] else ("· " if r["thin"] else "✓ ")
        L.append(f"  {mark}{r['name']}: {notify.esc(r['value'])} "
                 f"<i>(limit {notify.esc(r['limit'])})</i>")
    if hit:
        L.append("  <i>A breach means the live result has left the range the research "
                 "produced. It is a decision to make, not an automatic stop.</i>")
    else:
        L.append("  <i>Thresholds were set in advance from the research distribution; "
                 "a dot means too little data to judge yet.</i>")
    L.append("")
    return L
