"""Paper-trading monitor for the 10 followed wallets.

PAPER ONLY. This process places no orders, signs nothing, and holds no keys. It
reads public Polymarket data and keeps a simulated ledger.

    python bot.py            run the loop
    python bot.py --once     one cycle, then exit (useful for cron or a smoke test)
    python bot.py --report   send the daily report now and exit
    python bot.py --status   print current state without notifying
"""

import argparse
import signal
import sys
import time

import config
from pmpaper import (competitions, db, ledger, log, names, notify, poller, rebalancer,
                     reconcile, report, streak)

LOGGER = log.get("bot")
_stop = False


def _handle_stop(signum, frame):
    global _stop
    _stop = True
    LOGGER.info("signal %s received, finishing cycle then exiting", signum)


def fmt_quote(ev):
    """The line that says what the trade would really have cost.

    The stake above it is booked at their price, which is what the walk-forward
    measured. This is the same dollars at the price actually resting on the book
    when we saw the fill: fewer shares when we are chasing them, more on the
    occasions the market has come back to us.
    """
    q = ev.get("quote_price")
    if not q or not ev.get("real_shares") or not ev.get("paper_shares"):
        return None
    d = ev["real_shares"] / ev["paper_shares"] - 1.0
    # On an add these counts describe THIS fill, not the position, and printing
    # a bare share number directly under "Position now ... shares" reads as a
    # contradiction. Say which one it is.
    what = "this fill" if ev.get("action") == "add" else "we would hold"
    if abs(d) < 0.0005:
        return f"<i>Book now {q:.3f} — same size</i>"
    return (f"<i>Book now {q:.3f} → {what} {ev['real_shares']:,.1f} shares "
            f"({d:+.1%} vs booked)</i>")


def fmt_open(ev):
    L = [f"🟢 <b>New position</b> · {names.tag(ev['wallet'])}"]
    L.append(notify.esc(ev["title"][:110]) if ev["title"] else "(untitled market)")
    L.append(f"Outcome: <b>{notify.esc(ev['outcome'])}</b> @ <b>{ev['price']:.3f}</b>")
    L.append(f"Paper stake: <b>${ev['paper_usd']:,.2f}</b> ({ev['paper_shares']:,.1f} shares)")
    qz = fmt_quote(ev)
    if qz:
        L.append(qz)
    L.append(f"<i>they staked ${ev['their_usd']:,.0f}</i>")
    return "\n".join(L)


def fmt_add(ev):
    L = [
        f"➕ <b>Added</b> · {names.tag(ev['wallet'])}",
        notify.esc(ev["title"][:110]) if ev["title"] else "(untitled market)",
        f"{notify.esc(ev['outcome'])} @ <b>{ev['price']:.3f}</b> "
        f"· +${ev['paper_usd']:,.2f}",
        f"Position now ${ev['total_cost']:,.2f} ({ev['total_shares']:,.1f} shares)",
    ]
    qz = fmt_quote(ev)
    if qz:
        L.append(qz)
    return "\n".join(L)


def fmt_sold(ev):
    icon = "✅" if ev["pnl"] >= 0 else "❌"
    head = "Closed (they sold)" if ev["action"] == "closed_sold" else "Trimmed"
    L = [f"{icon} <b>{head}</b> · {names.tag(ev['wallet'])}"]
    L.append(notify.esc(ev["title"][:110]) if ev["title"] else "(untitled market)")
    L.append(f"Exit @ <b>{ev['price']:.3f}</b> · P&amp;L <b>{notify.money(ev['pnl'])}</b>")
    if ev["action"] == "trim":
        L.append(f"<i>{ev['remaining_shares']:,.1f} shares still open</i>")
    return "\n".join(L)


def fmt_resolved(ev, running):
    icon = "🎉" if ev["won"] else "💀"
    L = [f"{icon} <b>{'WON' if ev['won'] else 'LOST'}</b> · {names.tag(ev['wallet'])}"]
    L.append(notify.esc(ev["title"][:110]) if ev["title"] else "(untitled market)")
    L.append(f"Held <b>{notify.esc(ev['outcome'])}</b> from {ev['entry_price']:.3f}")
    L.append(f"Stake ${ev['cost']:,.2f} → P&amp;L <b>{notify.money(ev['pnl'])}</b>")
    L.append(f"<i>Running total {notify.money(running)}</i>")
    return "\n".join(L)


def fmt_exited(ev, running):
    """Exit notification.

    A resolved loser is reported as LOST, not as an exit. Winners vanish from
    the wallet's holdings the moment they are redeemed, so they book within
    minutes; losers sit at curPrice 0 until the market is formally closed. Both
    arrive here, and calling them both "exited" made every notification read as
    a win.
    """
    lost = ev.get("reason") == "resolved_lost"
    icon = "💀" if lost else ("✅" if ev["pnl"] >= 0 else "❌")
    head = "LOST" if lost else "They exited"
    L = [f"{'' if lost else '🚪 '}{icon} <b>{head}</b> · {names.tag(ev['wallet'])}"]
    L.append(notify.esc(ev["title"][:110]) if ev["title"] else "(untitled market)")
    if lost:
        L.append(f"Held <b>{notify.esc(ev['outcome'])}</b> from "
                 f"{ev['entry_price']:.3f} → resolved worthless")
    else:
        L.append(f"Held <b>{notify.esc(ev['outcome'])}</b> from {ev['entry_price']:.3f} "
                 f"→ out at <b>{ev['price']:.3f}</b>")
    L.append(f"Stake ${ev['cost']:,.2f} · P&amp;L <b>{notify.money(ev['pnl'])}</b>")
    L.append("<i>" + ("Market resolved against them."
                      if lost else
                      "Spotted by reconciliation, not the trade feed — "
                      "their position is gone.")
             + f" Running total {notify.money(running)}</i>")
    return "\n".join(L)


def fmt_trimmed(ev):
    return "\n".join([
        f"✂️ <b>They reduced</b> · {names.tag(ev['wallet'])}",
        notify.esc(ev["title"][:110]) if ev["title"] else "(untitled market)",
        f"Cut {ev['frac']:.0%} at <b>{ev['price']:.3f}</b> · "
        f"P&amp;L on the slice {notify.money(ev['pnl'])}",
        f"<i>${ev['remaining_cost']:,.2f} still open</i>",
    ])


def fmt_benched(ev):
    """The P&L shown is the WALLET's on its own bets, not ours: the bench reads
    their record, including the trades we never copied."""
    L = [f"🧊 <b>Benched</b> · {names.tag(ev['wallet'])}",
         f"{len(ev['results'])} straight losses on their own bets. New positions from "
         "this wallet are skipped until one of their bets wins."]
    for r in ev["results"]:
        L.append(f"  {notify.money(r['pnl'])} theirs · {notify.esc((r['title'] or '')[:60])}")
    L.append("<i>Their skipped trades are still tracked to settlement, so the bench "
             "lifts on its own. Positions already open are unaffected.</i>")
    return "\n".join(L)


def fmt_reinstated(ev):
    L = [f"🔥 <b>Back in</b> · {names.tag(ev['wallet'])}",
         "One of their bets won. Copying their new positions again."]
    r = ev.get("result")
    if r:
        L.append(f"  {notify.money(r['pnl'])} theirs · {notify.esc((r['title'] or '')[:60])}")
    return "\n".join(L)


def rules_line():
    parts = []
    if config.STREAK_SKIP_LOSSES:
        parts.append(f"bench after {config.STREAK_SKIP_LOSSES} straight losses")
    if config.SKIP_LOSING_COMPETITIONS:
        comps = competitions.current()
        parts.append("skip " + (notify.esc(", ".join(comps)) if comps else "no competitions"))
    return "Rules: " + (" · ".join(parts) if parts else "none")


def check_stalls(con, state):
    """Tell the user when fills stop turning into positions.

    Everything else in this loop treats a copy failure as a logging matter. It
    is not: a fill that fails to record is a trade the ledger silently did not
    make, and the failure shows up nowhere the user looks. --status keeps
    reporting healthy counts because fills still arrive; only the age of the
    newest position gives it away.
    """
    row = con.execute(
        "SELECT COUNT(*) n, MAX(ts) t FROM events WHERE kind='error' AND ts > ?",
        (state["last_err_ts"],)).fetchone()
    if not row["n"]:
        return
    detail = con.execute(
        "SELECT detail FROM events WHERE kind='error' AND ts > ? ORDER BY ts DESC LIMIT 1",
        (state["last_err_ts"],)).fetchone()["detail"]
    state["last_err_ts"] = row["t"] or state["last_err_ts"]
    now = time.time()
    if now - state["last_err_alert"] < config.ERROR_ALERT_COOLDOWN:
        return
    state["last_err_alert"] = now
    notify.send("⚠️ <b>Copy failure</b>\n"
                f"{row['n']} error(s) since the last check. Latest:\n"
                f"<code>{notify.esc(str(detail)[:250])}</code>\n"
                "<i>Fills may not be becoming positions. The ledger is not "
                "advancing past the failure, so nothing is being lost while "
                "this stands — but it needs fixing.</i>")


def cycle(con, state, wallets):
    """One poll of every wallet, plus the sweeps, each on a per-cycle budget.

    Nothing in here may hold up a copy. The feeds are fetched together, the
    ledger is written on this thread, and the sweeps take a fixed slice of work
    per cycle rather than emptying their queue in one burst.
    """
    events, failed = poller.poll_wallets(con, wallets)
    for w, e in failed:
        # Both destinations on purpose: the events table feeds the daily
        # report's error count, but a poll failure that only lands there is
        # invisible in journalctl, which is where you look when the bot has
        # gone quiet.
        LOGGER.error("poll failed for %s: %s", w[:10], e)
        db.log_event(con, "error", f"poll {w[:10]}: {e}")
    failures = len(failed)

    state["polls"] += 1
    if config.RESOLVE_EVERY_N_POLLS and state["polls"] % config.RESOLVE_EVERY_N_POLLS == 0:
        try:
            events.extend(poller.check_resolutions(con))
        except Exception as e:
            db.log_event(con, "error", f"resolutions: {e}")
        # The bench's record of each wallet's own results. A failure here only
        # delays a bench starting or lifting -- no fill goes unrecorded -- so it
        # is logged loudly but does not raise the copy-failure alert.
        try:
            followed = set(wallets)
            events.extend(ev for ev in poller.check_shadow(con) if ev["wallet"] in followed)
        except Exception as e:
            try:
                con.rollback()
            except Exception:
                pass
            LOGGER.error("shadow settlement failed: %s", e)
            db.log_event(con, "shadow_error", str(e))

    # Reconcile against their live holdings. This is the only way an exit made
    # via a resting sell order, a merge, or an opposite-side buy becomes visible,
    # and it is what supplies the marks for long-dated open positions.
    # A slice of the wallets each cycle, in rotation: every wallet still gets
    # reconciled about as often as before, but no single cycle carries the whole
    # burst.
    if config.RECONCILE_EVERY_N_POLLS and state["polls"] % config.RECONCILE_EVERY_N_POLLS == 0:
        # A wallet a rebalance dropped can still be holding copied positions, and
        # its exits are worth mirroring for exactly as long as we are in the
        # trade: the backtest scored THEIR exit, not ours. Keep reconciling any
        # wallet with an open position, followed or not, until it is flat.
        holding = [r["wallet"] for r in con.execute(
            "SELECT DISTINCT wallet FROM positions WHERE status='open'")]
        pool = list(dict.fromkeys(list(wallets) + [w for w in holding if w not in wallets]))
        take = max(1, min(config.RECONCILE_WALLETS_PER_CYCLE, len(pool)))
        i = state.get("recon_i", 0)
        batch = [pool[(i + k) % len(pool)] for k in range(take)]
        state["recon_i"] = (i + take) % max(1, len(pool))
        try:
            events.extend(reconcile.sync(con, batch))
        except Exception as e:
            db.log_event(con, "error", f"reconcile: {e}")

    # Consecutive total failures mean the API or the network is gone. Say so
    # once, rather than letting silence look like "no trades happened".
    if failures == len(wallets):
        state["consecutive_failures"] += 1
        if state["consecutive_failures"] == config.FAILURE_ALERT_AFTER:
            notify.send("⚠️ <b>Paper bot degraded</b>\nEvery wallet poll has failed "
                        f"{config.FAILURE_ALERT_AFTER} cycles running. The ledger is intact; "
                        "data collection is not.")
    else:
        if state["consecutive_failures"] >= config.FAILURE_ALERT_AFTER:
            notify.send("✅ <b>Paper bot recovered</b> — polling again.")
        state["consecutive_failures"] = 0

    check_stalls(con, state)

    for ev in events:
        try:
            _notify_event(con, ev)
        except Exception as e:
            LOGGER.error("notify failed for %s: %s", ev.get("action"), e)
    return events


def _notify_event(con, ev):
    a = ev["action"]
    if a in ("open", "add"):
        if not config.NOTIFY_ON_OPEN or ev["paper_usd"] < config.NOTIFY_MIN_STAKE:
            return
        notify.send(fmt_open(ev) if a == "open" else fmt_add(ev))
        con.execute("UPDATE positions SET notified_open=1 WHERE id=?", (ev["position_id"],))
        con.commit()
    elif a in ("closed_sold", "trim"):
        if config.NOTIFY_ON_CLOSE:
            notify.send(fmt_sold(ev))
    elif a == "exited":
        if config.NOTIFY_ON_CLOSE:
            running = ledger.totals(con)["realized"]
            notify.send(fmt_exited(ev, running))
        con.execute("UPDATE positions SET notified_close=1 WHERE id=?", (ev["position_id"],))
        con.commit()
    elif a == "trimmed":
        if config.NOTIFY_ON_CLOSE:
            notify.send(fmt_trimmed(ev))
    elif a == "resolved":
        if config.NOTIFY_ON_CLOSE:
            running = ledger.totals(con)["realized"]
            notify.send(fmt_resolved(ev, running))
        con.execute("UPDATE positions SET notified_close=1 WHERE id=?", (ev["position_id"],))
        con.commit()
    elif a == "benched":
        notify.send(fmt_benched(ev))
    elif a == "reinstated":
        notify.send(fmt_reinstated(ev))


def status(con):
    t = ledger.totals(con)
    ws = config.wallets()
    print(f"wallets followed     : {len(ws)}")
    for w in ws:
        print(f"  {w[:10]}…  {names.label(w)}")
    print(f"entry band           : {config.ENTRY_MIN}-{config.ENTRY_MAX}")
    print(f"paper scale / cap    : {config.PAPER_SCALE:.2%} / ${config.PAPER_MAX_PER_TRADE:,.0f}")
    if config.SKIP_LOSING_COMPETITIONS:
        print(f"skipped competitions : {', '.join(competitions.current()) or 'none'}")
    else:
        print("skipped competitions : off")
    if config.STREAK_SKIP_LOSSES:
        benched = [names.label(w) for w in ws if streak.benched(con, w)]
        sh = con.execute(
            "SELECT SUM(status='open') o, SUM(status='settled') s FROM shadow").fetchone()
        print(f"benched wallets      : {', '.join(benched) or 'none'} "
              f"(after {config.STREAK_SKIP_LOSSES} straight losses)")
        print(f"shadow positions     : {sh['o'] or 0} open, {sh['s'] or 0} settled")
    else:
        print("losing-streak bench  : off")
    print(f"realised P&L         : ${t['realized']:,.2f}")
    print(f"settled              : {t['closed_count']} ({t['wins']}W/{t['losses']}L)")
    print(f"open positions       : {t['open_count']} (${t['open_cost']:,.2f} at risk)")
    print(f"fills recorded       : {con.execute('SELECT COUNT(*) c FROM fills').fetchone()['c']}")
    print(f"telegram configured  : {notify.enabled()}")
    print(f"next report          : {config.REPORT_HOUR:02d}:00 {config.REPORT_TZ}")
    from pmpaper import rebalancer as _rb
    last = _rb.last_rebalance_ts()
    if config.AUTO_REBALANCE and last:
        days = (last + config.REBALANCE_DAYS * 86400 - time.time()) / 86400
        print(f"next rebalance       : in {max(0, days):.1f} days "
              f"(runs at {config.REBALANCE_HOUR:02d}:00 {config.REPORT_TZ})")
    else:
        print(f"auto-rebalance       : {'on, unscheduled' if config.AUTO_REBALANCE else 'off'}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--status", action="store_true")
    args = ap.parse_args()

    con = db.init()
    names.load(con)

    if args.status:
        names.refresh(con, config.wallets())
        status(con)
        return 0
    if args.report:
        names.refresh(con, config.wallets())
        return 0 if report.maybe_send(con, force=True) else 1

    if not notify.enabled():
        LOGGER.warning("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set — "
                       "the ledger will still run but nothing will be delivered")

    signal.signal(signal.SIGINT, _handle_stop)
    signal.signal(signal.SIGTERM, _handle_stop)

    wl = rebalancer.WalletList()
    rebalancer.seed_if_unset()
    names.refresh(con, wl.wallets)
    runner = rebalancer.Runner()
    state = {"polls": 0, "consecutive_failures": 0,
             "last_err_ts": int(time.time()), "last_err_alert": 0.0}
    skips_seen = competitions.current()
    if not args.once:
        t = ledger.totals(con)
        nxt = rebalancer.last_rebalance_ts()
        when = (f"in {max(0, int((nxt + config.REBALANCE_DAYS * 86400 - time.time()) // 86400))}d"
                if nxt else "unscheduled")
        notify.send(
            "🤖 <b>Paper bot started</b>\n"
            f"Following {len(wl.wallets)} wallets · entry "
            f"{config.ENTRY_MIN:.2f}–{config.ENTRY_MAX:.2f}\n"
            f"{rules_line()}\n"
            f"Carrying {t['open_count']} open positions, "
            f"realised {notify.money(t['realized'])}\n"
            f"Daily report at {config.REPORT_HOUR:02d}:00 {config.REPORT_TZ}\n"
            + (f"Auto-rebalance every {config.REBALANCE_DAYS}d (next {when})\n"
               if config.AUTO_REBALANCE else "Auto-rebalance off\n")
            + "<i>Paper trading. No orders will be placed.</i>", quiet=True)
        db.log_event(con, "start")

    while not _stop:
        began = time.time()
        try:
            if wl.reload():
                names.refresh(con, wl.wallets)
                notify.send("♻️ <b>Wallet list reloaded</b>\n"
                            f"Now following {len(wl.wallets)} wallets. Open positions "
                            "in removed wallets stay open and settle normally.", quiet=True)
            skips = competitions.current()
            if skips != skips_seen:
                skips_seen = skips
                notify.send("🚫 <b>Competition skip list updated</b>\n"
                            + (notify.esc(", ".join(skips)) if skips
                               else "Skipping no competitions.")
                            + "\n<i>New positions there are skipped until the next "
                              "ranking. Positions already open are unaffected.</i>",
                            quiet=True)
            evs = cycle(con, state, wl.wallets)
            if evs:
                LOGGER.info("cycle produced %d event(s)", len(evs))
        except Exception as e:
            LOGGER.exception("cycle failed: %s", e)
            db.log_event(con, "error", f"cycle: {e}")
        try:
            report.maybe_send(con)
        except Exception as e:
            LOGGER.exception("report failed: %s", e)
            db.log_event(con, "error", f"report: {e}")

        try:
            if rebalancer.due() and not runner.running:
                if runner.start():
                    db.log_event(con, "rebalance_started")
        except Exception as e:
            LOGGER.exception("rebalance scheduling failed: %s", e)

        if args.once:
            break
        nap = max(1.0, config.POLL_SECONDS - (time.time() - began))
        # Sleep in slices so SIGTERM is honoured promptly instead of after a
        # whole poll interval, which matters for clean systemd restarts.
        end = time.time() + nap
        while time.time() < end and not _stop:
            time.sleep(min(1.0, end - time.time()))

    db.log_event(con, "stop")
    LOGGER.info("stopped")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
