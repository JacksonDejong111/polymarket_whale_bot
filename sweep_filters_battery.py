"""Everything besides P&L: a battery of lookahead-free filters on the live rule.

WALLET GATES change who is followed. Wallets are still ranked by net P&L over
the ranking window, but a wallet must also pass the gate -- measured on that same
window -- to take one of the ten places. A failure is replaced by the next best
wallet that passes.

TRADE FILTERS change which of the ten wallets' trades are copied, using only
what is visible when the trade appears: the market, the price, their stake, and
how long until the game starts.

HOW TO READ IT. About thirty variants are scored against a single baseline. If
none of them did anything at all, one or two would still clear a 95% interval by
luck, so one row beating the live rule proves nothing. A variant is worth acting
on only if it beats the live rule in at least four of five folds, the interval of
its change excludes zero, and there was a reason to expect it before looking.
Changes are measured by resampling whole wallets within folds (sweep_common.py).

Kickoff timing needs a market's scheduled start. A dated game market's end_date
is its start for some competitions and not others -- esports markets settle
BEFORE their end_date -- so a start time is only used for competitions whose
copied markets settle 1-12 hours after end_date. That is a property of the field,
not of anyone's returns. The check is printed.
"""

import math
import re
import statistics
import sys
from datetime import datetime, timezone

import sweep_common as sc

TOP_SCAN = 150
DAY, HOUR = sc.DAY, sc.HOUR
DATED = re.compile(r"-(\d{4}-\d{2}-\d{2})(?:-|$)")

GATES = [
    ("win rate >= 50%", lambda f, tr: f["win_rate"] >= 0.50),
    ("win rate >= 60%", lambda f, tr: f["win_rate"] >= 0.60),
    ("t-stat >= 1", lambda f, tr: f["t_stat"] >= 1.0),
    ("t-stat >= 2", lambda f, tr: f["t_stat"] >= 2.0),
    ("biggest win < 50% of all gains", lambda f, tr: f["top1"] < 0.50),
    ("biggest win < 25% of all gains", lambda f, tr: f["top1"] < 0.25),
    ("worst drawdown <= window P&L", lambda f, tr: f["dd_ratio"] <= 1.0),
    ("worst drawdown <= half window P&L", lambda f, tr: f["dd_ratio"] <= 0.5),
    ("profitable in 3+ of 4 sub-periods", lambda f, tr: f["quarters_up"] >= 3),
    ("profitable in all 4 sub-periods", lambda f, tr: f["quarters_up"] == 4),
    ("profitable on copyable trades", lambda f, tr: f["copy_pnl"] > 0),
    ("holds 70%+ of positions to settlement", lambda f, tr: f["held"] >= 0.70),
    ("trades out of 30%+ of positions", lambda f, tr: f["held"] < 0.70),
    ("moneyline >= 50% of their capital", lambda f, tr: f["ml_share"] >= 0.50),
    ("specialist: one competition >= 50%", lambda f, tr: f["top_comp"] >= 0.50),
    ("generalist: no competition >= 50%", lambda f, tr: f["top_comp"] < 0.50),
    ("active in the window's last 7 days", lambda f, tr: f["last_ts"] >= tr[1] - 7 * DAY),
    ("active in the window's last 14 days", lambda f, tr: f["last_ts"] >= tr[1] - 14 * DAY),
    ("favourite bettor: avg entry >= 0.60", lambda f, tr: f["avg_entry"] >= 0.60),
    ("avg entry >= 0.45", lambda f, tr: f["avg_entry"] >= 0.45),
]
PREV_GATE = ("profitable in the previous window too", lambda f, tr: f["prev_pnl"] > 0)

TRADES = [
    ("pre-game entries only", lambda r: r["kick"] is None or r["kick"] > 0),
    ("no entries > 24h before start", lambda r: r["kick"] is None or r["kick"] <= DAY),
    ("stake >= 0.5x their median", lambda r: r["conv"] is None or r["conv"] >= 0.5),
    ("stake >= 1x their median", lambda r: r["conv"] is None or r["conv"] >= 1.0),
    ("stake >= 2x their median", lambda r: r["conv"] is None or r["conv"] >= 2.0),
    ("stake >= 5x their median", lambda r: r["conv"] is None or r["conv"] >= 5.0),
    ("two-outcome markets only", lambda r: not r["neg_risk"]),
    ("no draw bets", lambda r: not (r["slug"] or "").endswith("-draw")),
]


def comp(r):
    return (r["slug"] or "?").split("-")[0]


def features(con, ws, lo, hi):
    """Per wallet, everything a gate needs, measured inside [lo, hi) only."""
    q = ",".join("?" * len(ws))
    rows = con.execute(
        "SELECT p.wallet w, p.capital_at_risk cap, p.net_pnl pnl, p.return_per_dollar rpd, "
        "       p.first_ts ts, p.resolution_ts rts, p.entry_price ep, p.shares_sold ss, "
        "       k.kind kind, m.slug slug "
        "FROM positions p LEFT JOIN market_kind k ON k.condition_id=p.condition_id "
        "LEFT JOIN markets m ON m.condition_id=p.condition_id "
        "WHERE p.resolved=1 AND p.first_ts>=? AND p.first_ts<? "
        "  AND p.capital_at_risk>0 AND p.return_per_dollar IS NOT NULL "
        f"  AND p.wallet IN ({q})", [lo, hi] + list(ws)).fetchall()
    last = {r["w"]: r["t"] for r in con.execute(
        f"SELECT wallet w, MAX(first_ts) t FROM positions WHERE wallet IN ({q}) "
        "AND first_ts>=? AND first_ts<? GROUP BY wallet", list(ws) + [lo, hi])}
    by = {}
    for r in rows:
        by.setdefault(r["w"], []).append(r)
    span = (hi - lo) / 4
    out = {}
    for w, g in by.items():
        n = len(g)
        cap = sum(x["cap"] for x in g)
        pnl = sum(x["pnl"] for x in g)
        rets = [x["rpd"] for x in g]
        mean = sum(rets) / n
        sd = statistics.pstdev(rets) if n > 1 else 0.0
        gains = sorted((x["pnl"] for x in g if x["pnl"] > 0), reverse=True)
        eq = peak = dd = 0.0
        for x in sorted(g, key=lambda x: x["rts"] or x["ts"]):
            eq += x["pnl"]
            peak = max(peak, eq)
            dd = max(dd, peak - eq)
        quarters = [0.0] * 4
        comps = {}
        for x in g:
            quarters[min(3, int((x["ts"] - lo) // span))] += x["pnl"]
            comps[comp(x)] = comps.get(comp(x), 0.0) + x["cap"]
        copy = [x for x in g if x["kind"] == "moneyline" and x["ep"] is not None
                and sc.LO <= x["ep"] <= sc.HI and x["cap"] >= sc.MIN_STAKE]
        out[w] = {
            "win_rate": sum(1 for v in rets if v > 0) / n,
            "t_stat": mean / (sd / math.sqrt(n)) if sd > 0 else 0.0,
            "top1": gains[0] / sum(gains) if gains else 1.0,
            "dd_ratio": dd / pnl if pnl > 0 else float("inf"),
            "quarters_up": sum(1 for v in quarters if v > 0),
            "copy_pnl": sum(x["pnl"] for x in copy),
            "held": sum(1 for x in g if (x["ss"] or 0) <= 1e-9) / n,
            "ml_share": sum(x["cap"] for x in g if x["kind"] == "moneyline") / cap,
            "top_comp": max(comps.values()) / cap,
            "last_ts": last.get(w, 0),
            "avg_entry": sum(x["ep"] * x["cap"] for x in g if x["ep"] is not None) / cap,
            "median_copy_cap": statistics.median([x["cap"] for x in copy]) if copy else None,
        }
    return out


def kickoff(r):
    """Seconds from entry to end_date for a dated game market; None otherwise."""
    m = DATED.search(r["slug"] or "")
    if not m or not r["end_date"]:
        return None
    try:
        start = datetime.fromisoformat(r["end_date"].replace("Z", "+00:00"))
        day = datetime.strptime(m.group(1), "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    if abs(start.timestamp() - day.timestamp()) > 36 * HOUR:
        return None
    return start.timestamp() - r["ts"]


def kick_bucket(r):
    k = r["kick"]
    if k is None:
        return "no reliable start time"
    if k <= 0:
        return "in play (after start)"
    if k <= HOUR:
        return "0-1h before start"
    if k <= 6 * HOUR:
        return "1-6h before start"
    if k <= DAY:
        return "6-24h before start"
    return "> 24h before start"


def conv_bucket(r):
    c = r["conv"]
    if c is None:
        return "no median (thin history)"
    if c < 0.5:
        return "< 0.5x their median"
    if c < 1:
        return "0.5-1x"
    if c < 2:
        return "1-2x"
    if c < 5:
        return "2-5x"
    return ">= 5x"


def struct_bucket(r):
    if (r["slug"] or "").endswith("-draw"):
        return "draw bet"
    if r["neg_risk"]:
        return "side in a multi-outcome market"
    return "two-outcome market"


def breakdown(title, folds, key, order):
    agg, tot = {}, 0.0
    for i, rows in enumerate(folds):
        for r in rows:
            d = agg.setdefault(key(r), {"p": 0.0, "c": 0.0, "n": 0, "f": {}})
            d["p"] += r["pnl"]
            d["c"] += r["cap"]
            d["n"] += 1
            e = d["f"].setdefault(i, [0.0, 0.0])
            e[0] += r["pnl"]
            e[1] += r["cap"]
            tot += r["cap"]
    print(title)
    print(f"  {'':<32}{'n':>7}{'capital':>9}{'return':>9}{'folds+':>8}")
    for b in order:
        if b not in agg:
            continue
        d = agg[b]
        fr = [p / c for p, c in d["f"].values() if c > 0]
        folds_up = f"{sum(1 for x in fr if x > 0)}/{len(fr)}"
        print(f"  {b:<32}{d['n']:>7,}{100 * d['c'] / tot:>8.1f}%{100 * d['p'] / d['c']:>8.2f}%"
              f"{folds_up:>8}")
    print()


def main():
    con = sc.connect()
    bad = sc.banned(con)
    wins = sc.windows()
    nf = len(wins) - 1
    base = []
    gate_folds = {name: [] for name, _ in GATES + [PREV_GATE]}
    swaps = {name: [0, 0] for name, _ in GATES + [PREV_GATE]}
    for i in range(nf):
        tr, te = wins[i], wins[i + 1]
        cand = sc.ranked(con, tr[0], tr[1], bad)
        top = cand[:TOP_SCAN]
        feats = features(con, top, tr[0], tr[1])
        prev = sc.window_pnl(con, *wins[i - 1]) if i > 0 else None
        for w, f in feats.items():
            f["prev_pnl"] = prev.get(w, (0.0, 0))[0] if prev is not None else None
        base_ws = cand[:sc.N]
        picks = {}
        for name, gate in GATES + ([PREV_GATE] if prev is not None else []):
            picks[name] = [w for w in top if w in feats and gate(feats[w], tr)][:sc.N]
        need = set(base_ws).union(*picks.values())
        rows = sc.copy_rows(con, sorted(need), te[0], te[1])
        by_w = {}
        for r in rows:
            r["kick_raw"] = kickoff(r)
            m = feats.get(r["w"], {}).get("median_copy_cap")
            r["conv"] = r["cap"] / m if m else None
            by_w.setdefault(r["w"], []).append(r)
        base.append([r for w in base_ws for r in by_w.get(w, [])])
        for name, ws in picks.items():
            gate_folds[name].append([r for w in ws for r in by_w.get(w, [])])
            swaps[name][0] += len(set(ws) - set(base_ws))
            swaps[name][1] += len(ws)

    lags = {}
    for rows in base:
        for r in rows:
            if r["kick_raw"] is not None and r["rts"] is not None:
                lags.setdefault(comp(r), []).append((r["rts"] - (r["ts"] + r["kick_raw"])) / HOUR)
    timed = {k for k, v in lags.items() if len(v) >= 10 and 1.0 <= statistics.median(v) <= 12.0}
    for folds in [base] + list(gate_folds.values()):
        for rows in folds:
            for r in rows:
                r["kick"] = r["kick_raw"] if comp(r) in timed else None

    s = sc.summary(base)
    lo, hi = sc.wallet_ci(base)
    print(f"walk-forward, {nf} folds; live rule = top {sc.N} by trailing net P&L, moneyline, "
          f"{sc.LO:.2f}-{sc.HI:.2f}, their stake >= ${sc.MIN_STAKE:.0f}")
    print(f"live rule {100 * s['ret']:.2f}% on {s['n']:,} positions; 95% interval resampling "
          f"whole wallets [{100 * lo:+.1f}%, {100 * hi:+.1f}%]\n")

    print("WALLET GATES -- ranked by net P&L, but a wallet must also pass the gate in the ranking window")
    print(sc.header())
    print(sc.line("live rule", base, base))
    for name, _ in GATES:
        sw, tot = swaps[name]
        print(sc.line(name, gate_folds[name], base,
                      extra=f"   {sw}/{nf * sc.N} places changed, {tot}/{nf * sc.N} filled"))
    name = PREV_GATE[0]
    sw, tot = swaps[name]
    print("\n  folds 2-5 only -- fold 1 has no previous window:")
    print(sc.line("live rule, folds 2-5", base[1:], base[1:]))
    print(sc.line(name, gate_folds[name], base[1:],
                  extra=f"   {sw}/{(nf - 1) * sc.N} places changed, {tot}/{(nf - 1) * sc.N} filled"))

    print("\nTRADE FILTERS -- same ten wallets, fewer of their trades")
    print(sc.header())
    print(sc.line("live rule", base, base))
    for name, keep in TRADES:
        print(sc.line(name, [[r for r in rows if keep(r)] for rows in base], base))
    print()

    breakdown("WHEN THEY ENTER, relative to the scheduled start", base, kick_bucket,
              ["> 24h before start", "6-24h before start", "1-6h before start",
               "0-1h before start", "in play (after start)", "no reliable start time"])
    breakdown("HOW BIG THE BET IS, relative to their median copyable stake in the ranking window",
              base, conv_bucket,
              ["< 0.5x their median", "0.5-1x", "1-2x", "2-5x", ">= 5x", "no median (thin history)"])
    breakdown("MARKET STRUCTURE", base, struct_bucket,
              ["two-outcome market", "side in a multi-outcome market", "draw bet"])

    print("CHECK -- is end_date the scheduled start? hours from end_date to settlement, dated games copied")
    print(f"  {'competition':<14}{'n':>6}{'p10':>8}{'median':>8}{'p90':>8}   start time")
    for k, v in sorted(lags.items(), key=lambda x: -len(x[1]))[:14]:
        v.sort()
        pick = lambda p: v[min(len(v) - 1, int(p * len(v)))]
        print(f"  {k:<14}{len(v):>6}{pick(.1):>8.1f}{pick(.5):>8.1f}{pick(.9):>8.1f}   "
              f"{'used' if k in timed else 'NOT used'}")
    print("  used only where the median market settles 1-12 hours after end_date, i.e. end_date is")
    print("  the start. Everything else falls in 'no reliable start time'.")

    print(f"\n{len(GATES) + 1 + len(TRADES)} variants against one baseline: expect one or two to clear "
          "their interval by luck alone.")
    print("Act on a row only if it beats the live rule in 4+ of 5 folds, its change interval excludes "
          "zero, and it has a reason.")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
