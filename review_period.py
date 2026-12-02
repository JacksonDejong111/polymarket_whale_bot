"""Everything the paper ledger did since a date, for the periodic check-in.

P&L and activity by week and by wallet, what each skip rule refused and what the
bench cost or saved, how late the bot sees fills and whether the poll loop is
running at the interval configured, the stop rules, and where the open money sits.

Every split here is a few weeks of one dominant wallet. Sections print their
sample size; a split with fewer than 20 settled positions is descriptive only.

    python review_period.py --dir papertrader/data/pt --since 2026-09-29
"""

import argparse
import datetime as dt
import json
import sqlite3
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "papertrader"))
from pmpaper import quotes, tripwire  # noqa: E402

PT = dt.timezone(dt.timedelta(hours=-7))
SCALE, CAP = 0.03, 1000.0


def when(ts, fmt="%m-%d %H:%M"):
    return dt.datetime.fromtimestamp(ts, PT).strftime(fmt) if ts else "-"


def pct(xs, q):
    s = sorted(xs)
    return s[int(q * (len(s) - 1))] if s else None


def comp(slug):
    return (slug or "?").split("-")[0].lower()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default="papertrader/data/pt")
    ap.add_argument("--since", default="2026-09-29")
    a = ap.parse_args()
    d = Path(a.dir)
    con = sqlite3.connect(f"file:{d / 'paper.db'}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    since = dt.datetime.fromisoformat(a.since).replace(tzinfo=PT).timestamp()
    followed = json.loads((d / "wallets.json").read_text()) if (d / "wallets.json").exists() else []
    names = {r["wallet"]: r["name"] for r in con.execute("SELECT wallet, name FROM wallet_names")}
    label = lambda w: (names.get(w) or w[:10])[:18]
    slug = {r["condition_id"]: r["slug"] for r in con.execute("SELECT condition_id, slug FROM markets")}

    lo, hi = con.execute("SELECT MIN(created), MAX(created) FROM fills").fetchone()
    print(f"LEDGER  fills {when(lo)} -> {when(hi)}   review window from {a.since}")
    for k, n in con.execute("SELECT kind, COUNT(*) FROM events WHERE ts>=? GROUP BY kind", (since,)):
        print(f"  events since: {k} x{n}")
    for r in con.execute("SELECT ts, detail FROM events WHERE kind='error' AND ts>=? ORDER BY ts DESC LIMIT 6", (since,)):
        print(f"    {when(r['ts'])}  {str(r['detail'])[:110]}")

    pos = [dict(r) for r in con.execute("SELECT * FROM positions")]
    st = [p for p in pos if p["status"] != "open" and p["final_pnl"] is not None and (p["cost_basis"] or 0) > 0.01]
    for p in st:
        p["slip_pnl"] = p["real_final_pnl"] if p["real_final_pnl"] is not None else p["final_pnl"]

    def block(rows):
        c = sum(p["cost_basis"] for p in rows)
        b = sum(p["final_pnl"] for p in rows)
        s = sum(p["slip_pnl"] for p in rows)
        w = sum(1 for p in rows if p["final_pnl"] > 0)
        return c, b, s, w, len(rows) - w

    print("\nTOTALS                      settled   W/L      deployed      booked   after slip   per $")
    for name, rows in (("before window", [p for p in st if (p["closed_ts"] or 0) < since]),
                       ("since window", [p for p in st if (p["closed_ts"] or 0) >= since]),
                       ("inception", st)):
        c, b, s, w, l_ = block(rows)
        print(f"  {name:24} {len(rows):6d}  {w:3d}/{l_:<3d}  ${c:11,.2f}  {b:+10,.2f}  {s:+10,.2f}  "
              f"{100 * s / c if c else 0:+6.2f}%")

    print("\nBY WEEK (settled by close date; new = positions opened)")
    wk = defaultdict(list)
    for p in st:
        if (p["closed_ts"] or 0) >= since:
            wk[int(((p["closed_ts"] - since) // (7 * 86400)))].append(p)
    opened = Counter(int((p["opened_ts"] - since) // (7 * 86400)) for p in pos if (p["opened_ts"] or 0) >= since)
    for i in sorted(set(wk) | set(opened)):
        c, b, s, w, l_ = block(wk[i])
        start = when(since + i * 7 * 86400, "%m-%d")
        print(f"  week of {start}: new {opened[i]:3d}  settled {len(wk[i]):3d} ({w}W/{l_}L)  "
              f"booked {b:+9,.2f}  after slip {s:+9,.2f}  deployed ${c:9,.2f}")

    print("\nBY WALLET since the window")
    fills = [dict(r) for r in con.execute("SELECT * FROM fills WHERE created>=?", (since,))]
    seen, cop = Counter(f["wallet"] for f in fills), Counter(f["wallet"] for f in fills if f["copied"])
    newp = Counter(p["wallet"] for p in pos if (p["opened_ts"] or 0) >= since)
    stake = defaultdict(float)
    for p in pos:
        if (p["opened_ts"] or 0) >= since:
            stake[p["wallet"]] += p["cost_basis"] or 0
    tot_stake = sum(stake.values()) or 1
    wallets = sorted(set(followed) | set(seen) | set(newp), key=lambda w: -stake[w])
    print("  wallet              fills  copied  new   settled  W/L     after slip   stake share  followed")
    for w in wallets:
        rows = [p for p in st if p["wallet"] == w and (p["closed_ts"] or 0) >= since]
        c, b, s, wi, l_ = block(rows)
        print(f"  {label(w):18} {seen[w]:6d} {cop[w]:6d} {newp[w]:4d}  {len(rows):7d}  {wi:3d}/{l_:<3d} {s:+11,.2f}"
              f"   {100 * stake[w] / tot_stake:8.1f}%   {'yes' if w in followed else ''}")
    last = {r[0]: r[1] for r in con.execute("SELECT wallet, MAX(ts) FROM fills GROUP BY wallet")}
    silent = [w for w in followed if not seen[w]]
    if silent:
        print("  followed, no fills in window: " + ", ".join(
            f"{label(w)} (last {when(last[w], '%m-%d') if w in last else 'never seen'})" for w in silent))

    print("\nWHY FILLS WERE NOT COPIED since the window")
    why = Counter()
    for f in fills:
        if not f["copied"]:
            r = (f["skip_reason"] or "?")
            key = ("entry outside band" if r.startswith("entry") else "their stake below floor" if r.startswith("their stake")
                   else "settles too far out" if r.startswith("settles in") else "benched" if r.startswith("benched")
                   else "competition skipped" if r.startswith("competition") else "sell, nothing held" if r.startswith("sell with")
                   else r[:40])
            why[(label(f["wallet"]), key)] += 1
    for (w, k), n in why.most_common(14):
        print(f"  {n:5d}  {w:18} {k}")

    print("\nBENCH: their results on positions it skipped, at our sizing")
    for name, cut in (("since window", since), ("whole run", 0)):
        rows = [dict(r) for r in con.execute(
            "SELECT * FROM shadow WHERE decision='benched' AND status='settled' AND cost>0 AND opened_ts>=?", (cut,))]
        ours = sum(min(SCALE * r["cost"], CAP) * r["pnl"] / r["cost"] for r in rows)
        won = sum(1 for r in rows if r["pnl"] > 0)
        verdict = "cost" if ours > 0 else "saved"
        print(f"  {name:13} {len(rows):3d} skipped positions settled, {won} won; copying them would have made "
              f"{ours:+,.2f} (the bench {verdict} that)")

    print("\nBY COMPETITION since the window (settled, after slippage)")
    cs = defaultdict(list)
    for p in st:
        if (p["closed_ts"] or 0) >= since:
            cs[comp(slug.get(p["condition_id"]))].append(p)
    skip = {}
    if (d / "skip_competitions.json").exists():
        skip = json.loads((d / "skip_competitions.json").read_text()).get("skip", {})
    for k, rows in sorted(cs.items(), key=lambda kv: -sum(p["cost_basis"] for p in kv[1]))[:12]:
        c, b, s, w, l_ = block(rows)
        print(f"  {k:12} n={len(rows):3d}  {w}W/{l_}L  {s:+9,.2f} on ${c:9,.2f}  {'(on skip list)' if k in skip else ''}")
    print(f"  skip list: {', '.join(sorted(skip)) or 'none'}")

    print("\nHOW LATE THE BOT SEES FILLS (freshest fill per poll, seconds)")
    first = {r[0]: r[1] for r in con.execute("SELECT wallet, MIN(created) FROM fills GROUP BY wallet")}
    allf = [dict(r) for r in con.execute("SELECT wallet, ts, created FROM fills WHERE ts IS NOT NULL")]
    allf = [f for f in allf if f["created"] > first[f["wallet"]] + 120]
    byweek = defaultdict(lambda: defaultdict(list))
    for f in allf:
        if f["created"] >= since:
            byweek[int((f["created"] - since) // (7 * 86400))][(f["wallet"], f["created"])].append(f["created"] - f["ts"])
    for i in sorted(byweek):
        fresh = [min(v) for v in byweek[i].values()]
        print(f"  week of {when(since + i * 7 * 86400, '%m-%d')}: polls {len(fresh):4d}  "
              f"min {min(fresh):4d}  p10 {pct(fresh, .1):4d}  median {pct(fresh, .5):4d}  p90 {pct(fresh, .9):4d}")
    polls = sorted({f["created"] for f in allf if f["created"] >= since})
    gaps = Counter(b - a_ for a_, b in zip(polls, polls[1:]) if 15 <= b - a_ <= 125)
    print("  gaps between polls that found fills, 15-125s: " + (", ".join(f"{g}s x{n}" for g, n in sorted(gaps.items())) or "none"))
    has20 = any(abs(g - t) <= 2 for g in gaps for t in (20, 40, 80, 100))
    print("  loop period looks like " + ("20 seconds" if has20 else "60 seconds (POLL_SECONDS=20 not in effect)" if gaps else "unknown"))

    s = quotes.summary(con, since_ts=since)
    if s.get("n"):
        print(f"\nSLIPPAGE since the window: {s['n']} quoted buys, share shortfall {100 * s['shortfall']:+.2f}% "
              f"(negative = we got MORE shares than they did), median {s['median_cents']:+.1f}c vs their fill")

    print("\nSTOP RULES (as the bot computes them now)")
    for r in tripwire.check(con):
        flag = "." if r.get("thin") else ("BREACHED" if r["breached"] else "ok")
        print(f"  {flag:9} {r['name']}: {r['value']} (limit {r['limit']})")

    print("\nOPEN POSITIONS")
    now = hi
    for p in sorted([p for p in pos if p["status"] == "open"], key=lambda p: str(p["end_date"] or "9")):
        mk = f"mark {p['mark_price']:.2f}" if p["mark_price"] is not None else "no mark"
        print(f"  {label(p['wallet']):18} ${p['cost_basis'] or 0:8.2f}  {mk:10}  ends {str(p['end_date'] or '?')[:10]}  "
              f"{(now - p['opened_ts']) / 86400:4.0f}d  {str(p['title'])[:46]}")


if __name__ == "__main__":
    main()
