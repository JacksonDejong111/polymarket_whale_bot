"""Pull every market that resolved inside the study window, with its outcome,
resolution timestamp and fee schedule. Resumable via the keyset cursor."""

import json
import sys
import time
from datetime import datetime, timezone

import config
from pmlib import categorize, db, http, log

LOGGER = log.get("collect_markets")
JOB = "markets"


def parse_ts(s):
    if not s:
        return None
    s = s.strip().replace("Z", "+00:00")
    if " " in s and "T" not in s:
        s = s.replace(" ", "T", 1)
    if s.endswith("+00"):
        s = s + ":00"
    try:
        return int(datetime.fromisoformat(s).replace(tzinfo=timezone.utc).timestamp())
    except ValueError:
        try:
            return int(datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).timestamp())
        except ValueError:
            return None


def resolved_index(outcome_prices):
    """Return the winning outcome index, or None if not a clean binary resolution."""
    try:
        vals = [float(x) for x in json.loads(outcome_prices or "[]")]
    except (ValueError, TypeError):
        return None
    if not vals:
        return None
    if max(vals) == 1.0 and vals.count(1.0) == 1 and all(v in (0.0, 1.0) for v in vals):
        return vals.index(1.0)
    return None


def upsert_market(con, m):
    fs = m.get("feeSchedule") or {}
    cond = m.get("conditionId")
    if not cond:
        return False
    op = m.get("outcomePrices")
    ridx = resolved_index(op)
    res_ts = parse_ts(m.get("closedTime")) or parse_ts(m.get("umaEndDate"))
    cat = categorize.classify(m.get("slug"), m.get("question"), m.get("category"))

    con.execute(
        """INSERT OR REPLACE INTO markets
        (condition_id,question,slug,category,raw_category,end_date,closed_time,uma_end_date,
         resolution_ts,outcomes,outcome_prices,resolved_index,resolution_clean,neg_risk,
         fee_rate,fee_exponent,fee_taker_only,fee_rebate_rate,fee_type,fees_enabled,volume)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            cond, m.get("question"), m.get("slug"), cat, m.get("category"),
            m.get("endDate"), m.get("closedTime"), m.get("umaEndDate"), res_ts,
            m.get("outcomes"), op, ridx, 1 if ridx is not None else 0,
            1 if m.get("negRisk") else 0,
            fs.get("rate"), fs.get("exponent"),
            1 if fs.get("takerOnly") else 0, fs.get("rebateRate"),
            m.get("feeType"), 1 if m.get("feesEnabled") else 0,
            float(m.get("volumeNum") or 0),
        ),
    )

    try:
        toks = json.loads(m.get("clobTokenIds") or "[]")
        outs = json.loads(m.get("outcomes") or "[]")
    except (ValueError, TypeError):
        toks, outs = [], []
    for i, t in enumerate(toks):
        con.execute(
            "INSERT OR REPLACE INTO tokens(token_id,condition_id,outcome,outcome_index) VALUES (?,?,?,?)",
            (str(t), cond, outs[i] if i < len(outs) else None, i),
        )
    return True


def main():
    con = db.init()
    db.log_event(con, JOB, "start")

    cur_row = con.execute(
        "SELECT detail FROM collection_state WHERE job=? AND key='cursor'", (JOB,)
    ).fetchone()
    cursor = cur_row["detail"] if cur_row and cur_row["detail"] else None
    if cursor:
        LOGGER.info("resuming from cursor %s", cursor[:40])

    total = con.execute("SELECT COUNT(*) c FROM markets").fetchone()["c"]
    pages = 0
    while True:
        params = {
            "limit": config.GAMMA_PAGE_LIMIT,
            "closed": "true",
            "end_date_min": config.WINDOW_START_ISO[:10],
            "end_date_max": config.WINDOW_END_ISO[:10],
        }
        if cursor:
            params["after_cursor"] = cursor
        d = http.get_json(
            f"{config.GAMMA_API}/markets/keyset", params,
            rate_key="gamma", per_sec=config.GAMMA_RATE_LIMIT_PER_SEC,
        )
        ms = d.get("markets", [])
        if not ms:
            break
        for m in ms:
            if upsert_market(con, m):
                total += 1
        cursor = d.get("next_cursor")
        pages += 1
        con.execute(
            "INSERT OR REPLACE INTO collection_state(job,key,status,detail,updated) VALUES (?,?,?,?,?)",
            (JOB, "cursor", "partial", cursor or "", int(time.time())),
        )
        con.commit()
        if pages % 20 == 0:
            LOGGER.info("page %d, %d markets stored", pages, total)
        if not cursor:
            break

    db.mark_done(con, JOB, "cursor", "done", "")
    con.commit()

    stats = con.execute(
        """SELECT COUNT(*) n,
                  SUM(resolution_clean) clean,
                  SUM(CASE WHEN resolution_ts IS NULL THEN 1 ELSE 0 END) no_ts,
                  SUM(CASE WHEN fee_rate IS NOT NULL THEN 1 ELSE 0 END) with_fee
           FROM markets"""
    ).fetchone()
    LOGGER.info(
        "markets=%d clean_resolution=%d missing_resolution_ts=%d with_fee_schedule=%d",
        stats["n"], stats["clean"] or 0, stats["no_ts"] or 0, stats["with_fee"] or 0,
    )
    for r in con.execute("SELECT category, COUNT(*) n FROM markets GROUP BY category ORDER BY n DESC"):
        LOGGER.info("  category %-10s %d", r["category"], r["n"])
    db.log_event(con, JOB, "done", f"{stats['n']} markets")
    con.close()


if __name__ == "__main__":
    sys.exit(main())
