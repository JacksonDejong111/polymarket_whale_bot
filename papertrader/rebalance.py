"""Self-contained rebalance: re-derive the top 10 wallets on the VPS.

The strategy is a rolling ranking. A frozen list of 10 decays into exactly the
stale leaderboard this project exists to avoid, so the list has to be rebuilt
from fresh data every REBALANCE_DAYS.

Doing that properly means ranking a WIDE universe by trailing net P&L, not
re-ordering the 10 already being followed -- otherwise no new wallet can ever
enter. The research database that produced the original ranking is ~20GB and
takes hours to rebuild, which is not something to put on a VPS, so this rebuilds
only what the ranking needs, scoped to the trailing window:

  1. page every market that resolved in the window above a volume floor, to get
     a resolution map        (~106k markets, ~1,000 requests over 61 days;
     about three times that over the default 180)
  2. sample markets and pull their trades to discover active wallets and how
     much capital each deployed
  3. keep the top CANDIDATE_POOL by capital -- measured on the real data, a
     screen of the top ~821 by capital contains all 10 of the true top 10 by
     net P&L, so 1,500 has comfortable margin
  4. pull those wallets' fills, rebuild positions, score them against the
     resolution map
  5. drop market-maker-like wallets (two-sided, or a high-volume grinder), rank
     by net P&L, take the top 10. Maker share is sampled from the chain and
     printed, but excludes nobody unless REBALANCE_MAKER_SCREEN is on
  6. list the competitions those ten lost money on over the window, for the
     bot's competition skip rule (pmpaper/competitions.py)

Only markets that resolved inside the window are scored, so the ranking counts
settled outcomes only -- the only kind a live ranking can see.

Positions in markets below the volume floor are not scored. That is deliberate:
they are not copyable at size anyway, and it keeps the resolution map bounded.

Runs in about 30-45 minutes over 61 days, longer over 180. Resumable: every stage
checkpoints, so an interrupted run picks up where it stopped rather than starting
over.

    python rebalance.py --dry-run     compute and print, change nothing
    python rebalance.py --apply       write wallets.json and notify
"""

import argparse
import concurrent.futures as cf
import datetime as dt
import json
import random
import re
import sqlite3
import sys
import time
from pathlib import Path

import config
from pmpaper import competitions, dataapi, http, log, notify

def _utc(ts):
    """Timezone-aware UTC. datetime.utcfromtimestamp is deprecated from
    Python 3.12 and the target box runs 3.14, so use the aware form."""
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc)


LOGGER = log.get("rebalance")
ROOT = Path(__file__).parent
WORK_DB = ROOT / "data" / "rebalance.db"

VOLUME_FLOOR = 5000.0        # markets below this are not copyable at size
MARKET_SAMPLE = 2500         # markets to pull trades from, for wallet discovery
CANDIDATE_POOL = 1500        # wallets to score, screened by capital deployed
MIN_POSITIONS = 20           # a wallet needs this many scored positions to rank
TOP_N = 10
MAX_PAGES_PER_WALLET = 30    # pages of 1,000 fills inside the window. Version 1
                             # stopped at 10,000 rows; version 2's cursor does not,
                             # so this only bounds the very busiest wallets

# Market-maker exclusion. Only the rules computable from fills alone are applied
# here; the maker-share rule needs chain access and is applied separately when
# an RPC is reachable.
MM_TWO_SIDED_PCT = 0.30
MM_MIN_TRADES = 2000
MM_MAX_MEAN_RET = 0.005

RPC_ENDPOINTS = [
    "https://polygon.gateway.tenderly.co",
    "https://polygon.drpc.org",
]
EXCHANGES = {
    "0x4bfb41d5b3570defd03c39a9a4d8de6bd8b8982e",
    "0xc5d563a36ae78145c45a50134d48a1215220f80a",
    "0xe111180000d2663c0091e4f400237545b87b996b",
}
TOPIC_V1 = "0xd0a08e8c493f9c94f29311604c9de1b4e8c8d4c06bd0c789af57f2d65bfec0f6"
TOPIC_V2 = "0xd543adfd945773f1a62f74f0ee55a5e3b9b1a28262980ba90b1a89f2ea84d8ee"
MAKER_SAMPLE_TXS = 25
MAKER_SHORTLIST = 40
MAX_MAKER_SHARE = 0.35

# Stages 2 and 3 are latency-bound: thousands of independent HTTP calls whose
# cost is round-trip time, not compute. Single-threaded they take ~46 minutes.
# Threaded against a higher shared rate limit they take ~10. The limiter is
# keyed, so this never competes with the bot's own polling budget.
FETCH_WORKERS = 8
FETCH_RATE = 12.0
RATE_KEY = "rebalance"

_PROP = re.compile(config.PROP_MARKET, re.I)

SCHEMA = """
CREATE TABLE IF NOT EXISTS mkt (
    condition_id TEXT PRIMARY KEY, resolved_index INTEGER, tokens TEXT,
    volume REAL, title TEXT, resolution_ts INTEGER, neg_risk INTEGER, slug TEXT);
CREATE TABLE IF NOT EXISTS cand (
    wallet TEXT PRIMARY KEY, notional REAL DEFAULT 0, fills_seen INTEGER DEFAULT 0,
    markets_seen INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS wfill (
    wallet TEXT, key TEXT, condition_id TEXT, token_id TEXT, side TEXT,
    price REAL, size REAL, ts INTEGER, tx TEXT, PRIMARY KEY (wallet, key));
CREATE TABLE IF NOT EXISTS score (
    wallet TEXT PRIMARY KEY, pnl REAL, capital REAL, positions INTEGER,
    two_sided REAL, mean_ret REAL, n_fills INTEGER,
    maker_share REAL, maker_n INTEGER, excluded TEXT);
CREATE TABLE IF NOT EXISTS stage (name TEXT PRIMARY KEY, done INTEGER, detail TEXT);
"""


def workdb():
    WORK_DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(WORK_DB, timeout=60)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    # A run resumed from before slugs were stored has none, and the competition
    # skip list is built from them.
    if "slug" not in {r[1] for r in con.execute("PRAGMA table_info(mkt)")}:
        con.execute("ALTER TABLE mkt ADD COLUMN slug TEXT")
    con.commit()
    return con


def stage_done(con, name):
    r = con.execute("SELECT done FROM stage WHERE name=?", (name,)).fetchone()
    return bool(r and r["done"])


def mark_stage(con, name, detail=""):
    con.execute("INSERT OR REPLACE INTO stage(name,done,detail) VALUES (?,1,?)", (name, detail))
    con.commit()


def _resolved_index(outcome_prices):
    try:
        vals = [float(x) for x in json.loads(outcome_prices or "[]")]
    except (TypeError, ValueError):
        return None
    if not vals:
        return None
    if max(vals) == 1.0 and vals.count(1.0) == 1 and all(v in (0.0, 1.0) for v in vals):
        return vals.index(1.0)
    return None


def _ts(s):
    if not s:
        return None
    s = str(s).strip().replace("Z", "+00:00")
    if " " in s and "T" not in s:
        s = s.replace(" ", "T", 1)
    if s.endswith("+00"):
        s += ":00"
    try:
        return int(dt.datetime.fromisoformat(s).timestamp())
    except ValueError:
        return None


def _token_map(markets):
    """token id -> (condition id, outcome index), from the stored token lists."""
    out = {}
    for cid, m in markets.items():
        try:
            for i, t in enumerate(json.loads(m["tokens"] or "[]")):
                out[str(t)] = (cid, i)
        except (TypeError, ValueError):
            continue
    return out


# ------------------------------------------------------------------ stage 1
def collect_markets(con, lo, hi):
    if stage_done(con, "markets"):
        LOGGER.info("markets already collected (%d)",
                    con.execute("SELECT COUNT(*) c FROM mkt").fetchone()["c"])
        return
    cursor = None
    n = 0
    next_mark = 0
    t0 = time.time()
    while True:
        # volume_num_min filters SERVER-side. Without it this pages every market
        # in the window and discards ~90% client-side, which turns a 4-minute
        # stage into a 50-minute one: a 61-day window holds ~1.2M markets but
        # only ~106k above the floor.
        params = {"limit": 100, "closed": "true",
                  "volume_num_min": VOLUME_FLOOR,
                  "end_date_min": _utc(lo).strftime("%Y-%m-%d"),
                  "end_date_max": _utc(hi).strftime("%Y-%m-%d")}
        if cursor:
            params["after_cursor"] = cursor
        # Cursor paging is inherently sequential and cannot be threaded, but it
        # can at least run at the rebalance rate rather than the poll rate.
        d = http.get_json(f"{config.GAMMA_API}/markets/keyset", params,
                          per_sec=FETCH_RATE, rate_key=RATE_KEY)
        ms = d.get("markets", [])
        if not ms:
            break
        rows = []
        for m in ms:
            vol = float(m.get("volumeNum") or 0)
            if vol < VOLUME_FLOOR:
                continue
            ridx = _resolved_index(m.get("outcomePrices"))
            if ridx is None:
                continue
            rts = _ts(m.get("closedTime") or m.get("umaEndDate"))
            if rts is None or not (lo <= rts < hi):
                continue
            rows.append((m.get("conditionId"), ridx, m.get("clobTokenIds"), vol,
                         m.get("question"), rts, 1 if m.get("negRisk") else 0,
                         m.get("slug")))
        if rows:
            con.executemany(
                """INSERT OR REPLACE INTO mkt(condition_id,resolved_index,tokens,volume,
                                              title,resolution_ts,neg_risk,slug)
                   VALUES (?,?,?,?,?,?,?,?)""", rows)
            con.commit()
            n += len(rows)
        cursor = d.get("next_cursor")
        if not cursor:
            break
        # Log on crossing each 5,000 boundary. `n % 5000 < 100` fires on every
        # page while n is small, which buries the log in its own progress lines.
        if n // 5000 > next_mark:
            next_mark = n // 5000
            LOGGER.info("  markets %d (%.0fs)", n, time.time() - t0)
    mark_stage(con, "markets", str(n))
    LOGGER.info("stage 1: %d in-window markets above $%.0f volume (%.0fs)",
                n, VOLUME_FLOOR, time.time() - t0)


# ------------------------------------------------------------------ stage 2
def discover_candidates(con):
    if stage_done(con, "candidates"):
        LOGGER.info("candidates already discovered (%d)",
                    con.execute("SELECT COUNT(*) c FROM cand").fetchone()["c"])
        return
    ids = [r["condition_id"] for r in con.execute("SELECT condition_id FROM mkt")]
    rng = random.Random(int(time.time()) // 86400)  # stable within a day, moves between runs
    rng.shuffle(ids)
    sample = ids[:MARKET_SAMPLE]
    LOGGER.info("stage 2: pulling trades for %d sampled markets (%d threads)",
                len(sample), FETCH_WORKERS)
    t0 = time.time()

    def fetch_market(cid):
        agg = {}
        for r in dataapi.trades({"condition": cid, "limit": 1000}, pages=2,
                                per_sec=FETCH_RATE, rate_key=RATE_KEY):
            w = (r.get("proxyWallet") or "").lower()
            if not w:
                continue
            a = agg.setdefault(w, [0, 0.0])
            a[0] += 1
            a[1] += float(r.get("size") or 0) * float(r.get("price") or 0)
        return agg

    def job2(cid):
        try:
            return cid, fetch_market(cid), None
        except Exception as e:
            return cid, None, e

    # Fetch in parallel, write on this thread only: the aggregate uses += on
    # conflict, so two writers would double-count a wallet's notional.
    with cf.ThreadPoolExecutor(max_workers=FETCH_WORKERS) as ex:
        for i, (cid, agg, err) in enumerate(ex.map(job2, sample)):
            if err is not None:
                LOGGER.warning("  market %s failed: %s", cid[:12], err)
                continue
            try:
                for w, (cnt, notional) in agg.items():
                    con.execute(
                        """INSERT INTO cand(wallet,notional,fills_seen,markets_seen)
                           VALUES (?,?,?,1)
                           ON CONFLICT(wallet) DO UPDATE SET
                             notional=notional+excluded.notional,
                             fills_seen=fills_seen+excluded.fills_seen,
                             markets_seen=markets_seen+1""", (w, notional, cnt))
                con.commit()
            except Exception as e:
                LOGGER.warning("  market %s store failed: %s", cid[:12], e)
            if (i + 1) % 250 == 0:
                tot = con.execute("SELECT COUNT(*) c FROM cand").fetchone()["c"]
                LOGGER.info("  %d/%d markets, %d wallets (%.0fs)",
                            i + 1, len(sample), tot, time.time() - t0)
    mark_stage(con, "candidates")
    LOGGER.info("stage 2: %d wallets discovered (%.0fs)",
                con.execute("SELECT COUNT(*) c FROM cand").fetchone()["c"], time.time() - t0)


# ------------------------------------------------------------------ stage 3
def load_panel(path):
    """A fixed list of wallets to score, instead of discovering them.

    This is how the validated universe gets re-ranked without rebuilding the
    20GB research database: hand it the panel and it scores those wallets against
    fresh markets in the same half hour it would have spent discovering new ones.
    Accepts a JSON array or one address per line.
    """
    text = Path(path).read_text()
    try:
        return [str(w).lower() for w in json.loads(text)]
    except ValueError:
        return [ln.strip().lower() for ln in text.splitlines()
                if ln.strip() and not ln.strip().startswith("#")]


def collect_candidate_fills(con, lo, hi, pool=None):
    if pool is None:
        pool = [r["wallet"] for r in con.execute(
            "SELECT wallet FROM cand ORDER BY notional DESC LIMIT ?", (CANDIDATE_POOL,))]
    done = {r["wallet"] for r in con.execute("SELECT DISTINCT wallet FROM wfill")}
    todo = [w for w in pool if w not in done]
    LOGGER.info("stage 3: %d candidate wallets, %d already fetched, %d to go",
                len(pool), len(done), len(todo))
    t0 = time.time()

    def fetch_wallet(w):
        rows = dataapi.trades({"user": w, "limit": 1000, "start": lo, "end": hi},
                              pages=MAX_PAGES_PER_WALLET, per_sec=FETCH_RATE, rate_key=RATE_KEY)
        keep = []
        for r in rows:
            ts = int(r.get("timestamp") or 0)
            if not (lo <= ts < hi):
                continue
            key = (f"{r.get('transactionHash')}|{r.get('asset')}|{r.get('side')}"
                   f"|{r.get('size')}|{r.get('price')}|{ts}")
            keep.append((w, key, r.get("conditionId"), str(r.get("asset")),
                         r.get("side"), float(r.get("price") or 0),
                         float(r.get("size") or 0), ts, r.get("transactionHash")))
        return keep

    def job3(w):
        try:
            return w, fetch_wallet(w), None
        except Exception as e:
            return w, None, e

    with cf.ThreadPoolExecutor(max_workers=FETCH_WORKERS) as ex:
        for i, (w, keep, err) in enumerate(ex.map(job3, todo)):
            if err is not None:
                LOGGER.warning("  wallet %s failed: %s", w[:10], err)
                continue
            if keep:
                con.executemany(
                    """INSERT OR IGNORE INTO wfill(wallet,key,condition_id,token_id,side,
                                                   price,size,ts,tx) VALUES (?,?,?,?,?,?,?,?,?)""",
                    keep)
            # Record the wallet even with no in-window fills, so a resume skips it.
            con.execute("INSERT OR IGNORE INTO wfill(wallet,key) VALUES (?, '__none__')", (w,))
            con.commit()
            if (i + 1) % 100 == 0:
                LOGGER.info("  %d/%d wallets (%.0fs)", i + 1, len(todo), time.time() - t0)
    LOGGER.info("stage 3 done (%.0fs)", time.time() - t0)
    return pool


# ------------------------------------------------------------------ stage 4
def score_candidates(con, pool):
    markets = {r["condition_id"]: r for r in con.execute("SELECT * FROM mkt")}
    tokidx = _token_map(markets)
    LOGGER.info("stage 4: scoring against %d markets / %d tokens", len(markets), len(tokidx))

    con.execute("DELETE FROM score")
    scored = 0
    for w in pool:
        fills = con.execute(
            "SELECT * FROM wfill WHERE wallet=? AND key!='__none__' ORDER BY ts", (w,)).fetchall()
        if not fills:
            continue
        pos = {}
        bought_tokens = {}
        for f in fills:
            tk = f["token_id"]
            meta = tokidx.get(tk)
            if meta is None:
                continue  # market outside the volume floor / window: not scored
            cid, oidx = meta
            p = pos.setdefault(tk, {"cid": cid, "oidx": oidx, "bought": 0.0, "sold": 0.0,
                                    "cost": 0.0, "proceeds": 0.0, "n": 0})
            p["n"] += 1
            if f["side"] == "BUY":
                p["bought"] += f["size"]
                p["cost"] += f["size"] * f["price"]
                bought_tokens.setdefault(cid, set()).add(tk)
            else:
                p["sold"] += f["size"]
                p["proceeds"] += f["size"] * f["price"]

        pnl = capital = 0.0
        n_pos = 0
        rets = []
        for tk, p in pos.items():
            net = p["bought"] - p["sold"]
            if net < -1e-9 or p["cost"] <= 0:
                continue  # shares acquired off-book; not scoreable
            m = markets[p["cid"]]
            payout = 1.0 if p["oidx"] == m["resolved_index"] else 0.0
            gross = p["proceeds"] + net * payout - p["cost"]
            pnl += gross
            capital += p["cost"]
            rets.append(gross / p["cost"])
            n_pos += 1
        if n_pos < MIN_POSITIONS or capital <= 0:
            continue

        # two-sided: bought BOTH outcome tokens of a binary market
        binary = {cid: toks for cid, toks in bought_tokens.items()
                  if not markets[cid]["neg_risk"]}
        two_sided = (sum(1 for t in binary.values() if len(t) > 1) / len(binary)) if binary else 0.0
        mean_ret = sum(rets) / len(rets)
        con.execute(
            """INSERT OR REPLACE INTO score(wallet,pnl,capital,positions,two_sided,
                                            mean_ret,n_fills) VALUES (?,?,?,?,?,?,?)""",
            (w, pnl, capital, n_pos, two_sided, mean_ret, len(fills)))
        scored += 1
    con.commit()
    LOGGER.info("stage 4: %d wallets scored", scored)


# ------------------------------------------------------------------ stage 5
def _rpc(method, params):
    """Try each endpoint before giving up. Providers refuse in provider-specific
    ways, so retrying the same one just burns the budget on a host that will keep
    saying no."""
    import urllib.request
    last = None
    for url in RPC_ENDPOINTS:
        try:
            req = urllib.request.Request(
                url, data=json.dumps({"jsonrpc": "2.0", "method": method,
                                      "params": params, "id": 1}).encode(),
                headers={"Content-Type": "application/json", "User-Agent": "papertrader/1.0"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                d = json.loads(resp.read().decode())
            if "error" in d:
                last = d["error"]
                continue
            return d.get("result")
        except Exception as e:
            last = e
    raise RuntimeError(f"all RPC endpoints failed: {last}")


def maker_share(wallet, txs):
    """Fraction of the wallet's fills where it provided liquidity.

    A fill's taker row is the one whose `taker` topic equals the emitting
    exchange contract; every other row in the transaction is a maker fill.
    """
    mk = n = 0
    pad = wallet.lower().replace("0x", "")
    for tx in txs:
        try:
            rc = _rpc("eth_getTransactionReceipt", [tx])
        except Exception:
            continue
        if not rc:
            continue
        for lg in rc.get("logs", []):
            addr = lg["address"].lower()
            if addr not in EXCHANGES or lg["topics"][0] not in (TOPIC_V1, TOPIC_V2):
                continue
            if lg["topics"][2][-40:].lower() != pad:
                continue
            n += 1
            if lg["topics"][3][-40:].lower() != addr[-40:]:
                mk += 1
    return (mk / n if n else None), n


def apply_exclusions(con):
    rows = con.execute("SELECT * FROM score ORDER BY pnl DESC").fetchall()
    for r in rows:
        reasons = []
        if r["two_sided"] >= MM_TWO_SIDED_PCT:
            reasons.append(f"two_sided({r['two_sided']:.2f})")
        if r["n_fills"] >= MM_MIN_TRADES and abs(r["mean_ret"]) <= MM_MAX_MEAN_RET:
            reasons.append(f"grinder(n={r['n_fills']})")
        if reasons:
            con.execute("UPDATE score SET excluded=? WHERE wallet=?",
                        (";".join(reasons), r["wallet"]))
    con.commit()

    # Maker share needs chain access; only the shortlist that could actually be
    # picked is worth the RPC calls. Degrades to a warning if no RPC is reachable.
    short = con.execute(
        "SELECT wallet FROM score WHERE excluded IS NULL ORDER BY pnl DESC LIMIT ?",
        (MAKER_SHORTLIST,)).fetchall()
    LOGGER.info("stage 5: sampling maker share for the top %d candidates", len(short))
    rng = random.Random(11)
    for r in short:
        w = r["wallet"]
        txs = [x["tx"] for x in con.execute(
            "SELECT DISTINCT tx FROM wfill WHERE wallet=? AND tx IS NOT NULL", (w,))]
        if len(txs) > MAKER_SAMPLE_TXS:
            txs = rng.sample(txs, MAKER_SAMPLE_TXS)
        try:
            share, n = maker_share(w, txs)
        except Exception as e:
            LOGGER.warning("  maker share unavailable (%s); skipping this filter", e)
            break
        con.execute("UPDATE score SET maker_share=?, maker_n=? WHERE wallet=?", (share, n, w))
        if config.REBALANCE_MAKER_SCREEN and share is not None and n >= 10 and share > MAX_MAKER_SHARE:
            con.execute("UPDATE score SET excluded=? WHERE wallet=?",
                        (f"maker_heavy({share:.2f})", w))
        con.commit()


def pick(con):
    return con.execute(
        """SELECT * FROM score WHERE excluded IS NULL ORDER BY pnl DESC LIMIT ?""",
        (TOP_N,)).fetchall()


# ------------------------------------------------------------------ stage 6
def copyable_positions(con, wallets):
    """The chosen wallets' positions the bot would have copied, scored the way
    stage 4 scores them: entry inside the band, their stake at least
    MIN_THEIR_STAKE, not a prop. Every one is in a market that resolved inside
    the window."""
    markets = {r["condition_id"]: r for r in con.execute("SELECT * FROM mkt")}
    tokidx = _token_map(markets)
    out = []
    for w in wallets:
        pos = {}
        for f in con.execute("SELECT * FROM wfill WHERE wallet=? AND key!='__none__'", (w,)):
            meta = tokidx.get(f["token_id"])
            if meta is None:
                continue
            p = pos.setdefault(f["token_id"], {"meta": meta, "bought": 0.0, "sold": 0.0,
                                               "cost": 0.0, "proceeds": 0.0})
            if f["side"] == "BUY":
                p["bought"] += f["size"]
                p["cost"] += f["size"] * f["price"]
            else:
                p["sold"] += f["size"]
                p["proceeds"] += f["size"] * f["price"]
        for p in pos.values():
            net = p["bought"] - p["sold"]
            if net < -1e-9 or p["bought"] <= 0 or p["cost"] < config.MIN_THEIR_STAKE:
                continue
            if not (config.ENTRY_MIN <= p["cost"] / p["bought"] <= config.ENTRY_MAX):
                continue
            cid, oidx = p["meta"]
            m = markets[cid]
            if _PROP.search(m["title"] or ""):
                continue
            payout = 1.0 if oidx == m["resolved_index"] else 0.0
            out.append({"slug": m["slug"], "cap": p["cost"],
                        "pnl": p["proceeds"] + net * payout - p["cost"]})
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=config.REBALANCE_LOOKBACK_DAYS)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--fresh", action="store_true", help="discard any partial run")
    ap.add_argument("--wallets-file",
                    help="score only these wallets and skip discovery: this is how the "
                         "validated panel gets re-ranked without rebuilding the research "
                         "database")
    a = ap.parse_args()
    if not a.apply and not a.dry_run:
        a.dry_run = True

    if a.fresh and WORK_DB.exists():
        WORK_DB.unlink()
    con = workdb()

    hi = int(time.time())
    lo = hi - a.days * 86400
    LOGGER.info("rebalance window %s .. %s",
                _utc(lo).date(), _utc(hi).date())
    t0 = time.time()
    if a.apply:
        notify.send(f"🔄 <b>Rebalance started</b>\nRe-ranking wallets over the last "
                    f"{a.days} days. This takes 30-45 minutes or more.", quiet=True)

    collect_markets(con, lo, hi)
    fixed = load_panel(a.wallets_file) if a.wallets_file else None
    if fixed:
        LOGGER.info("scoring a fixed panel of %d wallets; discovery skipped", len(fixed))
    else:
        discover_candidates(con)
    pool = collect_candidate_fills(con, lo, hi, fixed)
    score_candidates(con, pool)
    apply_exclusions(con)
    top = pick(con)

    if len(top) < TOP_N:
        msg = (f"Rebalance produced only {len(top)} eligible wallets (need {TOP_N}). "
               f"Keeping the existing list.")
        LOGGER.error(msg)
        if a.apply:
            notify.send(f"⚠️ <b>Rebalance aborted</b>\n{notify.esc(msg)}")
        return 1

    current = config.wallets()
    new = [r["wallet"] for r in top]
    added = [w for w in new if w not in current]
    dropped = [w for w in current if w not in new]

    copyable = copyable_positions(con, new)
    skip = competitions.losers(copyable)
    if copyable and not any(r["slug"] for r in copyable):
        LOGGER.warning("no market slugs stored -- this run resumed from before they were "
                       "collected, so the competition skip list is empty. Rerun with --fresh.")

    print(f"\n{'#':>3} {'wallet':<44}{'net P&L':>13}{'capital':>13}{'ret':>8}{'pos':>6}{'maker':>8}")
    for i, r in enumerate(top, 1):
        mk = f"{100 * r['maker_share']:.0f}%" if r["maker_share"] is not None else "-"
        print(f"{i:>3} {r['wallet']:<44}{r['pnl']:>+13,.0f}{r['capital']:>13,.0f}"
              f"{100 * r['pnl'] / r['capital']:>7.1f}%{r['positions']:>6}{mk:>8}")
    print(f"\nchurn: +{len(added)} / -{len(dropped)}   (elapsed {(time.time() - t0) / 60:.0f} min)")
    for w in added:
        print(f"   ADD  {w}")
    for w in dropped:
        print(f"   DROP {w}")
    print(f"\ncompetitions to skip, from {len(copyable)} copyable positions: "
          + (", ".join(f"{k} ({v['pnl']:+,.0f})" for k, v in skip.items()) or "none"))

    if not a.apply:
        print("\n(dry run - pass --apply to write wallets.json)")
        return 0

    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    hist = ROOT / "wallets_history"
    hist.mkdir(exist_ok=True)
    (hist / f"wallets-{stamp}.json").write_text(config.WALLETS_FILE.read_text())
    config.WALLETS_FILE.write_text(json.dumps(new, indent=1))
    LOGGER.info("wrote %s (previous kept in wallets_history/)", config.WALLETS_FILE)
    competitions.save(skip, lo, hi, "rebalance.py", len(copyable))
    LOGGER.info("wrote %s", config.SKIP_COMPETITIONS_FILE)

    L = [f"✅ <b>Rebalance complete</b> — {len(added)} in, {len(dropped)} out",
         f"<i>window {_utc(lo).date()} .. "
         f"{_utc(hi).date()} · {(time.time() - t0) / 60:.0f} min</i>", ""]
    L.append("<b>New top 10 by trailing net P&amp;L</b>")
    for i, r in enumerate(top, 1):
        flag = " 🆕" if r["wallet"] in added else ""
        L.append(f"{i}. <code>{notify.short(r['wallet'])}</code> "
                 f"{notify.money(r['pnl'])} on ${r['capital']:,.0f} "
                 f"({100 * r['pnl'] / r['capital']:+.0f}%){flag}")
    if dropped:
        L.append("")
        L.append("<b>Dropped</b>")
        for w in dropped:
            L.append(f"  <code>{notify.short(w)}</code>")
        L.append("<i>Open positions in dropped wallets stay open and will be "
                 "settled normally; only new copying stops.</i>")
    L.append("")
    L.append("<b>Competitions skipped</b>: "
             + (notify.esc(", ".join(skip)) if skip else "none"))
    notify.send("\n".join(L))

    # The working set is large; keep only the stage table so the next run starts clean.
    con.close()
    try:
        WORK_DB.unlink()
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
