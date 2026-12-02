"""Fetch new fills per wallet, and resolve markets for open positions."""

import concurrent.futures as cf
import json
import time

import config
from pmpaper import dataapi, db, http, ledger, log, names, streak

LOGGER = log.get("poller")


def watermark(con, wallet):
    r = con.execute("SELECT last_ts FROM watermarks WHERE wallet=?", (wallet,)).fetchone()
    return r["last_ts"] if r else None


def set_watermark(con, wallet, ts):
    con.execute(
        """INSERT INTO watermarks(wallet,last_ts,updated) VALUES (?,?,?)
           ON CONFLICT(wallet) DO UPDATE SET last_ts=excluded.last_ts, updated=excluded.updated""",
        (wallet, ts, int(time.time())))
    con.commit()


def fetch_fills(wallet, since=None, limit=None):
    """Their fills newest first. With `since`, everything after that moment,
    following the cursor back as far as it takes: a normal poll returns a handful
    of rows in one request, and after a feed outage the whole gap is fetched so
    the shadow ledger misses nothing. Without it, the newest TRADES_PER_POLL.

    Its own rate key: the trades feed is the one path that must never queue
    behind a burst of book quotes or market lookups."""
    params = {"user": wallet, "limit": limit or config.TRADES_PER_POLL}
    pages = 1
    if since is not None:
        params["start"] = int(since)
        params["limit"] = limit or 1000
        pages = config.CATCHUP_PAGES
    return dataapi.trades(params, pages=pages, rate_key="trades")


def apply_fills(con, wallet, rows, first_run_lookback_s=6 * 3600):
    """Apply every fill newer than the watermark. On a wallet's first ever poll
    only a short lookback is taken -- otherwise startup would replay months of
    history and fire hundreds of notifications for trades already resolved."""
    if not isinstance(rows, list) or not rows:
        return []
    wm = watermark(con, wallet)
    names.observe(con, wallet, rows[0])

    if wm is None:
        wm = int(time.time()) - first_run_lookback_s
        LOGGER.info("%s first poll, seeding watermark at -%dh", wallet[:10],
                    first_run_lookback_s // 3600)
        # Persist the seed immediately. The watermark used to be written only
        # when a poll found fresh fills, so a wallet that had not traded in the
        # lookback window re-seeded on every cycle and logged this line once a
        # minute forever -- which buried real warnings in the journal.
        set_watermark(con, wallet, wm)

    fresh = [r for r in rows if int(r.get("timestamp") or 0) > wm]
    fresh.sort(key=lambda r: int(r.get("timestamp") or 0))
    out = []
    last_ok = None
    for f in fresh:
        ts_f = int(f.get("timestamp") or 0)
        try:
            ev = ledger.apply_fill(con, wallet, f)
        except Exception as e:
            # Discard the half-written fill. apply_fill inserts the fills row
            # before the position and commits them together, so a position that
            # fails leaves an uncommitted fills row on the connection -- which
            # the NEXT fill's commit then writes anyway. That is how a fill ends
            # up marked copied=1 with no position behind it: the audit trail
            # claims a trade the ledger never made.
            try:
                con.rollback()
            except Exception:
                pass
            # STOP, do not skip. The watermark used to advance to the newest
            # fill in the batch regardless of whether each one was recorded, so
            # a fill that threw was stepped over and never seen again -- silent,
            # permanent data loss. Halting here means the next cycle retries it;
            # re-applying the ones that already succeeded is free because fills
            # are deduped on seen_key. A fill that fails forever stalls this one
            # wallet, which is the correct outcome: it is loud, and it is not
            # loss.
            LOGGER.error("apply_fill failed for %s at ts=%s: %s", wallet[:10], ts_f, e)
            db.log_event(con, "error", f"apply_fill {wallet[:10]} ts={ts_f}: {e}")
            break
        last_ok = ts_f
        if ev:
            out.append(ev)
    if last_ok is not None:
        set_watermark(con, wallet, last_ok)
    return out


def poll_wallet(con, wallet, first_run_lookback_s=6 * 3600):
    """One wallet, fetched and applied. Used by one-off runs and tests."""
    try:
        rows = fetch_fills(wallet, since=watermark(con, wallet))
    except Exception as e:
        LOGGER.warning("fetch failed for %s: %s", wallet[:10], e)
        raise
    return apply_fills(con, wallet, rows, first_run_lookback_s)


def poll_wallets(con, wallets, first_run_lookback_s=6 * 3600):
    """Every wallet's feed fetched at once, then applied on this thread.

    The fetches are independent round trips whose cost is latency, not compute,
    so waiting for them one at a time adds seconds to every cycle for nothing.
    Writes stay single-threaded: two writers would interleave a fill and the
    position it belongs to.

    Returns (events, failures) instead of raising, so one dead feed cannot stop
    the other nine from being applied.
    """
    if not wallets:
        return [], []

    # Read on this thread: the connection is not shared with the fetch workers.
    since = {w: watermark(con, w) for w in wallets}

    def grab(w):
        try:
            return w, fetch_fills(w, since=since[w]), None
        except Exception as e:
            return w, None, e

    workers = max(1, min(config.POLL_WORKERS, len(wallets)))
    with cf.ThreadPoolExecutor(max_workers=workers) as ex:
        fetched = list(ex.map(grab, wallets))

    events, failures = [], []
    for w, rows, err in fetched:
        if err is not None:
            failures.append((w, err))
            continue
        try:
            events.extend(apply_fills(con, w, rows, first_run_lookback_s))
        except Exception as e:
            failures.append((w, e))
    return events, failures


# ------------------------------------------------------------------ resolution

def market_info(con, condition_id, max_age_s=None):
    """Cached market lookup. Unresolved markets are re-checked; resolved ones are
    frozen so a settled market is never fetched twice.

    The source is the CLOB market object, NOT Gamma's /markets list. Gamma drops a
    market from that list the moment it closes -- it answers with an empty array
    for precisely the markets that need settling -- so the cache never learned
    that anything had resolved. Measured on the live ledger: 95 cached markets,
    not one of them marked closed, while positions in them had already paid out.
    Every settlement was coming from reconciliation instead, and the losing-streak
    bench could never fire because no tracked position ever reached a result.

    The CLOB object carries `closed` and a per-token `winner` flag for open and
    settled markets alike, which is all this needs.
    """
    max_age_s = config.MARKET_RECHECK_SECONDS if max_age_s is None else max_age_s
    r = con.execute("SELECT * FROM markets WHERE condition_id=?", (condition_id,)).fetchone()
    now = int(time.time())
    if r and r["closed"] and r["resolved_index"] is not None:
        return r
    if r and r["checked_ts"] and now - r["checked_ts"] < max_age_s:
        return r
    try:
        m = http.get_json(f"{config.CLOB_API}/markets/{condition_id}",
                          rate_key="clob", per_sec=config.CLOB_RATE_PER_SEC)
    except Exception as e:
        LOGGER.warning("market lookup failed for %s: %s", condition_id[:12], e)
        # A 404 is an answer: stop asking about it every sweep. Anything else is
        # transient and should be retried on the next one.
        if getattr(e, "code", None) == 404:
            con.execute(
                """INSERT INTO markets(condition_id,checked_ts) VALUES (?,?)
                   ON CONFLICT(condition_id) DO UPDATE SET checked_ts=excluded.checked_ts""",
                (condition_id, now))
            con.commit()
        return r

    toks = m.get("tokens") or []
    # Closed with exactly one winner, or it is not settled. A disputed or 50/50
    # market must not be scored as a win or a loss.
    winners = [i for i, t in enumerate(toks) if t.get("winner")]
    closed = 1 if m.get("closed") else 0
    ridx = winners[0] if (closed and len(winners) == 1) else None
    # The CLOB object carries no settlement time, only the scheduled end, so a
    # newly resolved market is stamped with the moment we saw it resolve.
    res_ts = (r["resolution_ts"] if r and r["resolution_ts"]
              else (now if ridx is not None else None))
    con.execute(
        """INSERT INTO markets(condition_id,title,slug,closed,resolved_index,outcomes,
                               clob_token_ids,resolution_ts,checked_ts,end_date,game_start)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(condition_id) DO UPDATE SET
             title=excluded.title, slug=excluded.slug, closed=excluded.closed,
             resolved_index=excluded.resolved_index, outcomes=excluded.outcomes,
             clob_token_ids=excluded.clob_token_ids,
             resolution_ts=excluded.resolution_ts, checked_ts=excluded.checked_ts,
             end_date=excluded.end_date, game_start=excluded.game_start""",
        (condition_id, m.get("question"), m.get("market_slug"), closed, ridx,
         json.dumps([t.get("outcome") for t in toks]),
         json.dumps([str(t.get("token_id")) for t in toks]), res_ts, now,
         m.get("end_date_iso"), m.get("game_start_time")))
    con.commit()
    return con.execute("SELECT * FROM markets WHERE condition_id=?", (condition_id,)).fetchone()


def token_index(market_row, token_id):
    try:
        toks = [str(t) for t in json.loads(market_row["clob_token_ids"] or "[]")]
    except (TypeError, ValueError):
        return None
    return toks.index(str(token_id)) if str(token_id) in toks else None


def check_resolutions(con, budget=None):
    """Settle any open paper position whose market has resolved.

    A market already known to be settled costs nothing to look up, so those are
    always paid. The rest are asked about least-recently-checked first and at
    most `budget` per sweep: this runs in the poll loop, and an unbounded run of
    lookups on a cold cache would delay copying live fills.
    """
    budget = config.RESOLVE_CHECKS_PER_SWEEP if budget is None else budget
    now = int(time.time())
    rows = con.execute(
        """SELECT p.*, m.closed m_closed, m.resolved_index m_ridx, m.checked_ts m_checked
           FROM positions p LEFT JOIN markets m ON m.condition_id=p.condition_id
           WHERE p.status='open' AND p.condition_id IS NOT NULL
           ORDER BY COALESCE(m.checked_ts, 0)""").fetchall()
    asked = 0
    events = []
    for pos in rows:
        if not (pos["m_closed"] and pos["m_ridx"] is not None):
            if pos["m_checked"] and now - pos["m_checked"] < config.MARKET_RECHECK_SECONDS:
                continue
            if asked >= budget:
                continue
            asked += 1
        m = market_info(con, pos["condition_id"])
        if not m or not m["closed"] or m["resolved_index"] is None:
            continue
        idx = token_index(m, pos["token_id"])
        if idx is None:
            LOGGER.warning("token %s not in market %s token list",
                           str(pos["token_id"])[:12], pos["condition_id"][:12])
            continue
        ev = ledger.settle(con, pos, m["resolved_index"], idx,
                           m["resolution_ts"] or int(time.time()))
        ev["title"] = pos["title"] or m["title"]
        events.append(ev)
    return events


def check_shadow(con):
    """Settle the shadow ledger the losing-streak bench reads, and report every
    wallet whose bench state changed.

    A market already known to be resolved costs nothing to look up. The rest are
    asked about least-recently-checked first, at most SHADOW_CHECKS_PER_SWEEP per
    sweep and no more than once per SHADOW_RECHECK_SECONDS each: this runs inside
    the poll loop, and an unbounded run of lookups here would delay copying live
    fills.
    """
    now = int(time.time())
    rows = con.execute(
        """SELECT s.*, m.closed m_closed, m.resolved_index m_ridx, m.checked_ts m_checked
           FROM shadow s LEFT JOIN markets m ON m.condition_id=s.condition_id
           WHERE s.status='open' AND s.condition_id IS NOT NULL
           ORDER BY COALESCE(m.checked_ts, 0)""").fetchall()
    if not rows:
        return []
    before = {w: bool(streak.benched(con, w)) for w in {r["wallet"] for r in rows}}
    asked = 0
    touched = set()
    for r in rows:
        if not (r["m_closed"] and r["m_ridx"] is not None):
            if r["m_checked"] and now - r["m_checked"] < config.SHADOW_RECHECK_SECONDS:
                continue
            if asked >= config.SHADOW_CHECKS_PER_SWEEP:
                continue
            asked += 1
        m = market_info(con, r["condition_id"], max_age_s=config.SHADOW_RECHECK_SECONDS)
        if not m or not m["closed"]:
            continue
        idx = token_index(m, r["token_id"])
        if m["resolved_index"] is None or idx is None:
            # Closed without a clean result, or a token the market does not list.
            # Resolutions can post late, so give it time before giving up.
            if now - (r["opened_ts"] or now) > config.SHADOW_VOID_DAYS * 86400:
                streak.void(con, r, now)
            continue
        streak.close(con, r, idx == m["resolved_index"], m["resolution_ts"], now)
        touched.add(r["wallet"])
    con.commit()

    events = []
    for w in sorted(touched):
        after = streak.benched(con, w)
        if bool(after) == before[w]:
            continue
        if after:
            events.append({"action": "benched", "wallet": w,
                           "results": [dict(x) for x in after]})
        else:
            last = streak.last_result(con, w)
            events.append({"action": "reinstated", "wallet": w,
                           "result": dict(last) if last else None})
    return events
