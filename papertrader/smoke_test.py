"""Exercise the skip rules, the shadow ledger, the stop rules and rebalance.py
on a COPY of the paper database, with synthetic fills and markets. No Telegram,
no order book, no market lookups: every market a fill touches is pre-seeded.

    python smoke_test.py                  uses data/paper.db as the starting copy
    python smoke_test.py --db PATH        any ledger, e.g. a server snapshot
"""

import argparse
import datetime as dt
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from contextlib import redirect_stdout
from pathlib import Path

BOT = Path(__file__).parent
ap = argparse.ArgumentParser()
ap.add_argument("--db", default=str(BOT / "data" / "paper.db"))
args = ap.parse_args()

HERE = Path(tempfile.mkdtemp(prefix="papertrader-smoke-"))
shutil.copy(args.db, HERE / "paper.db")
os.environ["PAPER_DB"] = str(HERE / "paper.db")
os.environ["SKIP_COMPETITIONS_FILE"] = str(HERE / "skip_competitions.json")
os.environ["TELEGRAM_BOT_TOKEN"] = ""
os.environ["TELEGRAM_CHAT_ID"] = ""
sys.path.insert(0, str(BOT))

import config  # noqa: E402
from pmpaper import competitions, db, ledger, poller, report, streak  # noqa: E402

FAILS = []


def check(ok, msg):
    print(("  ok   " if ok else "  FAIL ") + msg)
    if not ok:
        FAILS.append(msg)


con = db.init()
check("shadow" in {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")},
      "migration created the shadow table")
check("end_date" in {r[1] for r in con.execute("PRAGMA table_info(markets)")},
      "migration added the market end date")

W = "0x00000000000000000000000000000000000000aa"
NOW = int(time.time())
# Old enough that no live book quote is taken (QUOTE_MAX_LAG), young enough to be
# copied (MAX_FILL_AGE).
BASE = NOW - 1200
seq = [0]


def iso(ts):
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def pending(cond, toks):
    con.execute(
        """INSERT OR REPLACE INTO markets(condition_id,title,slug,closed,resolved_index,outcomes,
                                          clob_token_ids,resolution_ts,checked_ts)
           VALUES (?,?,?,0,NULL,'["Yes","No"]',?,NULL,?)""",
        (cond, "m", "s", json.dumps(toks), NOW))
    con.commit()


def resolve(token, won):
    con.execute("UPDATE markets SET closed=1, resolved_index=?, resolution_ts=? WHERE condition_id=?",
                (0 if won else 1, NOW - 60, "0xcond" + token))
    con.commit()


def ends(token, when_ts):
    con.execute("UPDATE markets SET end_date=? WHERE condition_id=?", (iso(when_ts), "0xcond" + token))
    con.commit()


def fill(token, side="BUY", price=0.5, size=200.0, slug="nba-lal-bos-2026-09-14"):
    seq[0] += 1
    cond = "0xcond" + token
    if not con.execute("SELECT 1 FROM markets WHERE condition_id=?", (cond,)).fetchone():
        pending(cond, [token, token + "x"])
    return {"proxyWallet": W, "side": side, "asset": token, "conditionId": cond,
            "price": price, "size": size, "timestamp": BASE + seq[0], "title": "Test " + token,
            "slug": slug, "outcome": "Yes", "transactionHash": f"0xtx{seq[0]}"}


def reason_of(token):
    r = con.execute("SELECT copied, skip_reason FROM fills WHERE wallet=? AND token_id=? "
                    "ORDER BY ts DESC LIMIT 1", (W, token)).fetchone()
    return r["copied"], r["skip_reason"] or ""


def shadow(token, wallet=W):
    return con.execute("SELECT * FROM shadow WHERE wallet=? AND token_id=?", (wallet, token)).fetchone()


print("copying and tracking")
ev = ledger.apply_fill(con, W, fill("A1"))
check(ev and ev["action"] == "open", "first copyable buy opens a paper position")
s = shadow("A1")
check(s is not None and s["decision"] == "copy" and abs(s["cost"] - 100) < 1e-9,
      "shadow row records the decision and their $100 cost")
ev = ledger.apply_fill(con, W, fill("A2"))
check(ev and ev["action"] == "open", "second position opens")
ev = ledger.apply_fill(con, W, fill("X1", price=0.95))
check(ev is None and shadow("X1") is None, "out-of-band buy is neither copied nor tracked")

print("two losses bench the wallet")
resolve("A1", False)
resolve("A2", False)
settled = poller.check_resolutions(con)
check(len([e for e in settled if e["wallet"] == W]) == 2, "paper positions settle")
evs = poller.check_shadow(con)
check([e["action"] for e in evs if e["wallet"] == W] == ["benched"], "check_shadow reports the bench")
check(streak.benched(con, W) is not None, "streak.benched is true after two losses")
check(abs(shadow("A1")["pnl"] + 100) < 1e-9, "a lost position scores -cost")

print("benched wallet is not copied, but still tracked")
ev = ledger.apply_fill(con, W, fill("A3"))
copied, why = reason_of("A3")
check(ev is None and copied == 0 and why.startswith("benched"), f"new entry skipped: {why!r}")
check(shadow("A3")["decision"] == "benched", "shadow decision is benched")
ev = ledger.apply_fill(con, W, fill("A3"))
check(ev is None and reason_of("A3")[1].startswith("benched"), "an add to a benched position is skipped")
check(abs(shadow("A3")["bought"] - 400) < 1e-9, "both skipped fills counted in the shadow position")

print("a position held before the rule is never refused")
con.execute("""INSERT INTO fills(seen_key,wallet,token_id,side,price,their_size,their_usd,ts,copied,created)
               VALUES ('prior-p1',?,'P1','BUY',0.5,100,50,?,1,?)""", (W, BASE - 200, NOW))
con.execute("""INSERT INTO positions(wallet,condition_id,token_id,outcome,title,shares,cost,cost_basis,
                                     entry_price,opened_ts,last_ts,status,real_shares,quoted_fills,total_fills)
               VALUES (?,'0xcondP1','P1','Yes','old',3,1.5,1.5,0.5,?,?,'open',3,0,1)""",
            (W, BASE - 200, BASE - 200))
con.commit()
ev = ledger.apply_fill(con, W, fill("P1"))
check(ev and ev["action"] == "add", "add to an already-held position is copied while benched")
s = shadow("P1")
check(s["decision"] == "copy" and abs(s["bought"] - 300) < 1e-9,
      "shadow backfills their earlier fill from the fills table")

print("a win lifts the bench")
resolve("A3", True)
evs = poller.check_shadow(con)
check([e["action"] for e in evs if e["wallet"] == W] == ["reinstated"], "check_shadow reports reinstatement")
check(abs(shadow("A3")["pnl"] - 200) < 1e-9, "a won position scores shares - cost")
ev = ledger.apply_fill(con, W, fill("A4"))
check(ev and ev["action"] == "open", "new entries copy again")

print("sells flow into the shadow position")
ev = ledger.apply_fill(con, W, fill("A4", side="SELL", price=0.6, size=50))
check(ev and ev["action"] == "trim", "their partial sell trims the paper position")
s = shadow("A4")
check(abs(s["sold"] - 50) < 1e-9 and abs(s["proceeds"] - 30) < 1e-9, "shadow records the sale")

print("sold more than bought is void, not scored")
ledger.apply_fill(con, W, fill("V1", size=100))
ledger.apply_fill(con, W, fill("V1", side="SELL", size=300))
resolve("V1", True)
poller.check_shadow(con)
check(shadow("V1")["status"] == "void", "off-book position voided")

print("settle window")
f = fill("W1")
ends("W1", NOW + 120 * 86400)
ev = ledger.apply_fill(con, W, f)
check(ev is None and reason_of("W1")[1].startswith("settles in"), "far-dated market skipped")
check(shadow("W1") is not None, "a far-dated entry still counts toward the bench")
f = fill("W2")
ends("W2", NOW + 2 * 86400)
ev = ledger.apply_fill(con, W, f)
check(ev and ev["action"] == "open", "a market settling this week still copies")
ev = ledger.apply_fill(con, W, fill("W3"))
check(ev and ev["action"] == "open", "no end date on file means copy, never refuse")
config.MAX_DAYS_TO_SETTLE = 0
f = fill("W4")
ends("W4", NOW + 120 * 86400)
ev = ledger.apply_fill(con, W, f)
check(ev and ev["action"] == "open", "MAX_DAYS_TO_SETTLE=0 turns it off")
config.MAX_DAYS_TO_SETTLE = 7

print("capacity and stop rules")
from pmpaper import quotes, tripwire  # noqa: E402

con.execute("""UPDATE fills SET quote_price=0.52, quote_mid=0.51, quote_depth=10,
               quote_vwap=0.55, quote_fillable=2.0, quote_levels=3
               WHERE token_id='A1' AND copied=1""")
con.commit()
cap = quotes.capacity(con)
check(cap["n"] >= 1 and cap["short_n"] >= 1, "capacity sees a stake bigger than the book")
book = {"price": 0.5, "depth": 2.0, "mid": 0.5, "ts": NOW, "spread": 0.01,
        "vwap": 0.52, "fillable": 1.25, "levels": 2}
real_for_fill = quotes.for_fill
quotes.for_fill = lambda tok, side, usd=None: dict(book)
config.SIZE_TO_DEPTH = 1
f = fill("D1")
f["timestamp"] = int(time.time()) - 10
ev = ledger.apply_fill(con, W, f)
check(ev and abs(ev["paper_usd"] - 1.25) < 1e-9, "stake trimmed to what the book could absorb")
config.SIZE_TO_DEPTH = 0
f = fill("D2")
f["timestamp"] = int(time.time()) - 10
ev = ledger.apply_fill(con, W, f)
check(ev and abs(ev["paper_usd"] - 3.0) < 1e-9, "with the switch off the stake is untouched")
quotes.for_fill = real_for_fill
rows = tripwire.check(con)
names = " | ".join(r["name"] for r in rows)
check(all(k in names for k in ("return per dollar", "drawdown", "slippage", "largest wallet"))
      and all({"name", "value", "limit", "breached"} <= set(r) for r in rows),
      f"every stop rule reported with its reading and limit ({len(rows)} rules)")
dd = next(r for r in rows if "drawdown" in r["name"])
check("now" in dd["value"], f"drawdown shows the current fall beside the deepest: {dd['value']!r}")
conc = lambda: next(r for r in tripwire.check(con) if "largest wallet" in r["name"])
config.TRIPWIRE_CONCENTRATION = 0.999
check(not conc()["breached"], "a limit above the reading is not flagged")
config.TRIPWIRE_CONCENTRATION = 0.01
check(conc()["breached"], "a limit below the reading is flagged")
config.TRIPWIRE_CONCENTRATION = 0.60

print("competition skip list")
check(competitions.current() == [], "no file, nothing skipped")
competitions.save({"nhl": {"pnl": -1.0, "capital": 10.0, "positions": 20}}, NOW - 86400, NOW, "test", 20)
check(competitions.current() == ["nhl"], "saved list is read back")
ev = ledger.apply_fill(con, W, fill("N1", slug="nhl-nyr-bos-2026-09-14"))
check(ev is None and reason_of("N1")[1].startswith("competition nhl"), "entry in a skipped competition refused")
check(shadow("N1") is not None and shadow("N1")["decision"] == "copy",
      "a competition-skipped entry still counts toward the bench")
ev = ledger.apply_fill(con, W, fill("B1", slug="nba-den-phx-2026-09-14"))
check(ev and ev["action"] == "open", "other competitions still copy")
time.sleep(0.05)
Path(os.environ["SKIP_COMPETITIONS_FILE"]).write_text("not json")
check(competitions.current() == [], "a broken file skips nothing")

print("rule switches")
config.STREAK_SKIP_LOSSES = 0
check(streak.benched(con, W) is None, "STREAK_SKIP_LOSSES=0 never benches")
config.STREAK_SKIP_LOSSES = 2
config.SKIP_LOSING_COMPETITIONS = 0
check(competitions.skipped("nhl-x") is False, "SKIP_LOSING_COMPETITIONS=0 skips nothing")
config.SKIP_LOSING_COMPETITIONS = 1

print("shadow lookups are budgeted")
for i in range(40):
    ledger.apply_fill(con, W, fill(f"Q{i}"))
con.execute("UPDATE markets SET checked_ts=? WHERE condition_id LIKE '0xcondQ%'", (NOW - 7200,))
con.commit()
unresolved = {r[0] for r in con.execute(
    """SELECT s.condition_id FROM shadow s LEFT JOIN markets m ON m.condition_id=s.condition_id
       WHERE s.status='open' AND NOT (COALESCE(m.closed,0)=1 AND m.resolved_index IS NOT NULL)""")}
calls = []
real = poller.market_info
poller.market_info = lambda c, cid, max_age_s=None: calls.append(cid) or real(c, cid, max_age_s=10 ** 9)
poller.check_shadow(con)
poller.market_info = real
stale = [c for c in calls if c in unresolved]
check(len(stale) == config.SHADOW_CHECKS_PER_SWEEP,
      f"stale lookups capped at {config.SHADOW_CHECKS_PER_SWEEP} per sweep (made {len(stale)})")

print("both sides of one market settle in the same sweep")


def scored(wallet, token, pnl, settled_ts, resolved_ts):
    con.execute(
        """INSERT INTO shadow(wallet,token_id,condition_id,title,slug,opened_ts,bought,cost,
                              sold,proceeds,decision,status,pnl,resolved_ts,settled_ts)
           VALUES (?,?,?,?,'s',?,0,0,0,0,'copy','settled',?,?,?)""",
        (wallet, token, "0x" + token, token, settled_ts - 3600, pnl, resolved_ts, settled_ts))
    con.commit()


T = NOW - 600
for tag, order in (("win side inserted first", (250.9, -805.74)),
                   ("loss side inserted first", (-805.74, 250.9))):
    w = "0x" + ("c" if order[0] > 0 else "d") * 40
    scored(w, "G1", 9081.7, T - 2400, T - 2400)
    scored(w, "S1", order[0], T, T + 2)
    scored(w, "S2", order[1], T, T + 2)
    scored(w, "G2", -2604.46, T, T + 3)
    check(streak.benched(con, w) is None, f"the side that had to lose does not bench ({tag})")
    check(streak.last_result(con, w)["pnl"] < 0, f"the latest result is still the later loss ({tag})")
w = "0x" + "e" * 40
scored(w, "S1", -805.74, T - 60, T - 60)
scored(w, "S2", 250.9, T - 60, T - 60)
scored(w, "L1", -10.0, T - 30, T - 30)
scored(w, "L2", -20.0, T, T)
check(streak.benched(con, w) is not None, "two genuine losses after a two-sided bet still bench")

print("data API v2")
from pmpaper import dataapi, http as phttp  # noqa: E402

V2_ROW = {"proxy_wallet": W, "side": "BUY", "token_id": "T9", "condition_id": "0xcondT9",
          "size": 100.0, "price": 0.5, "timestamp": NOW - 60, "title": "Test T9",
          "slug": "nba-x", "outcome": "Yes", "transaction_hash": "0xv2", "name": "n", "pseudonym": "p"}
calls = []


def fake_get(url, params=None, **kw):
    calls.append((url, dict(params or {})))
    if "cursor" not in (params or {}):
        return {"data": [dict(V2_ROW)], "pagination": {"has_more": True, "next_cursor": "c1"}}
    return {"data": [dict(V2_ROW, timestamp=NOW - 120, transaction_hash="0xv2b")],
            "pagination": {"has_more": False, "next_cursor": None}}


real_get = phttp.get_json
phttp.get_json = fake_get
rows = dataapi.trades({"user": W, "limit": 5}, pages=5)
check(len(rows) == 2 and calls[-1][1].get("cursor") == "c1" and calls[0][0].endswith("/v2/trades"),
      "trades follow the cursor to its end on /v2")
r0 = rows[0]
check(r0["asset"] == "T9" and r0["conditionId"] == "0xcondT9" and r0["transactionHash"] == "0xv2"
      and r0["proxyWallet"] == W, "v2 trade rows carry the v1 names the ledger keys on")
check(ledger.seen_key(W, r0) == ledger.seen_key(W, {"transactionHash": "0xv2", "asset": "T9", "side": "BUY",
                                                     "size": 100.0, "price": 0.5, "timestamp": NOW - 60}),
      "dedup key is identical for the same fill from v1 or v2")
calls.clear()
poller.fetch_fills(W, since=NOW - 3600)
check(calls[0][1].get("start") == NOW - 3600 and calls[0][1].get("limit") == 1000,
      "a poll asks for everything since the watermark")
calls.clear()
poller.fetch_fills(W)
check("start" not in calls[0][1] and len(calls) == 1, "without a watermark, one page of the newest fills")
phttp.get_json = lambda url, params=None, **kw: {"data": [{"token_id": "P9", "current_size": 3.0,
                                                           "current_price": 0.4, "end_date": "2026-12-01",
                                                           "redeemable": False}],
                                                  "pagination": {"next_cursor": None}}
from pmpaper import reconcile  # noqa: E402
pos = reconcile.live_positions(W)
check(pos.get("P9", {}).get("size") == 3.0 and pos["P9"]["curPrice"] == 0.4 and pos["P9"]["endDate"] == "2026-12-01",
      "v2 positions carry size, curPrice and endDate")
phttp.get_json = real_get

import urllib.error  # noqa: E402
import urllib.request  # noqa: E402
real_open = urllib.request.urlopen


def gone(*a, **k):
    raise urllib.error.HTTPError("https://x", 410, "Gone", {},
                                 io.BytesIO(b'{"error":"Data API v1 has been retired"}'))


urllib.request.urlopen = gone
try:
    phttp.get_json("https://data-api.polymarket.com/trades", {"user": W}, retries=1)
    msg = ""
except urllib.error.HTTPError as e:
    msg = str(e)
urllib.request.urlopen = real_open
check("v1 has been retired" in msg and "410" in msg, f"a 4xx carries the server's explanation: {msg[:70]!r}")

print("fills seen long after they happened")
old = fill("Z1")
old["timestamp"] = NOW - 5 * 3600
ev = ledger.apply_fill(con, W, old)
copied, why = reason_of("Z1")
check(ev is None and copied == 0 and why.startswith("seen 5.0h"), f"a stale entry is recorded, not copied: {why!r}")
check(shadow("Z1") is not None, "a stale entry still reaches the shadow ledger")
ev = ledger.apply_fill(con, W, fill("Z2"))
check(ev and ev["action"] == "open", "a fill twenty minutes old still copies")

print("report and status render")
body = report.build(con)
check("<b>Skip rules</b>" in body, "daily report has the skip-rules block")
check("settling too far out" in body, "report counts the settle-window skips")
import bot  # noqa: E402
buf = io.StringIO()
with redirect_stdout(buf):
    bot.status(con)
out = buf.getvalue()
check("benched wallets" in out and "shadow positions" in out, "--status shows the rules")
check("Back in" in bot.fmt_reinstated({"wallet": W, "result": {"title": "t", "pnl": 5.0}}),
      "reinstated message formats")

print("rebalance.py")
import rebalance  # noqa: E402
rebalance.WORK_DB = HERE / "rebalance.db"
old = sqlite3.connect(rebalance.WORK_DB)
old.execute("""CREATE TABLE mkt (condition_id TEXT PRIMARY KEY, resolved_index INTEGER, tokens TEXT,
               volume REAL, title TEXT, resolution_ts INTEGER, neg_risk INTEGER)""")
old.commit()
old.close()
wcon = rebalance.workdb()
check("slug" in {r[1] for r in wcon.execute("PRAGMA table_info(mkt)")}, "old work db gains the slug column")
wcon.executemany("INSERT INTO mkt(condition_id,resolved_index,tokens,volume,title,resolution_ts,neg_risk,slug) "
                 "VALUES (?,?,?,?,?,?,?,?)", [
                     ("C1", 0, '["t1","t2"]', 1e5, "Lakers vs Celtics", NOW, 0, "nba-lal-bos"),
                     ("C2", 1, '["t3","t4"]', 1e5, "Rangers vs Bruins", NOW, 0, "nhl-nyr-bos"),
                     ("C3", 0, '["t5","t6"]', 1e5, "Lakers vs Celtics: O/U 220.5", NOW, 0, "nba-lal-bos")])
wcon.executemany("INSERT INTO wfill(wallet,key,condition_id,token_id,side,price,size,ts,tx) "
                 "VALUES (?,?,?,?,?,?,?,?,?)", [
                     ("X", "k1", "C1", "t1", "BUY", 0.5, 200, NOW, "a"),
                     ("X", "k2", "C2", "t3", "BUY", 0.6, 200, NOW, "b"),
                     ("X", "k3", "C3", "t5", "BUY", 0.5, 200, NOW, "c"),
                     ("X", "k4", "C1", "t2", "BUY", 0.5, 50, NOW, "d")])
wcon.commit()
rows = rebalance.copyable_positions(wcon, ["X"])
got = sorted((r["slug"], round(r["pnl"], 2), round(r["cap"], 2)) for r in rows)
check(got == [("nba-lal-bos", 100.0, 100.0), ("nhl-nyr-bos", -120.0, 120.0)],
      f"copyable positions exclude props and dust: {got}")
config.COMPETITION_MIN_POSITIONS = 1
check(list(competitions.losers(rows)) == ["nhl"], "losing competition identified")
config.COMPETITION_MIN_POSITIONS = 15
check(competitions.losers(rows) == {}, "one position is below the 15-position floor")

wcon.executemany("INSERT INTO score(wallet,pnl,capital,positions,two_sided,mean_ret,n_fills) "
                 "VALUES (?,?,?,?,?,?,?)", [("M", 900.0, 1000.0, 30, 0.0, 0.1, 50),
                                            ("T", 800.0, 1000.0, 30, 0.0, 0.1, 50)])
wcon.commit()
real_share = rebalance.maker_share
rebalance.maker_share = lambda w, txs: ((0.9, 25) if w == "M" else (0.1, 25))
rebalance.MAKER_SHORTLIST = 5
config.REBALANCE_MAKER_SCREEN = 0
rebalance.apply_exclusions(wcon)
picked = [r["wallet"] for r in rebalance.pick(wcon)]
check(picked[:2] == ["M", "T"] and wcon.execute("SELECT maker_share FROM score WHERE wallet='M'").fetchone()[0] == 0.9,
      "maker share is measured but excludes nobody with the screen off")
config.REBALANCE_MAKER_SCREEN = 1
rebalance.apply_exclusions(wcon)
picked = [r["wallet"] for r in rebalance.pick(wcon)]
check("M" not in picked, "REBALANCE_MAKER_SCREEN=1 excludes a 90% maker")
rebalance.maker_share = real_share
config.REBALANCE_MAKER_SCREEN = 0
wcon.close()
con.close()

shutil.rmtree(HERE, ignore_errors=True)
print()
print("ALL PASSED" if not FAILS else f"{len(FAILS)} FAILED")
sys.exit(1 if FAILS else 0)
