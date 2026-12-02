"""Shared selection, scoring and statistics for the walk-forward filter sweeps.

Selection and scoring reproduce the live rule exactly -- top 10 by net P&L over
the previous 61-day window, moneyline markets only, entry price 0.30-0.90, their
stake at least $50 -- so every sweep that imports this is measured against the
same baseline, 10.66% on 2,888 positions, rather than its own copy of it.

The intervals differ from the earlier sweeps on purpose. Those resampled single
positions, treating 2,888 positions as 2,888 independent opinions. They are not:
the largest wallet averages 57% of a fold's copied capital, and a wallet's
positions share its skill and its luck. These resample whole wallets within each
fold, so the interval of a CHANGE asks whether it helps across wallets rather
than inside one of them.

For the level of return this is not a stricter test. The live rule's interval
comes out near [+7%, +15%] here against [+3.7%, +17.7%] by positions, because
holding each fold's composition fixed removes the variation between folds. With
ten wallets a fold and one of them carrying over half the capital, no resampling
scheme is reliable: treat every interval as approximate.
"""

import random

import config
from pmlib import db
import walk_forward as wf

N = 10
MIN_POS = config.MIN_RESOLVED_POSITIONS
LO, HI = 0.30, 0.90
MIN_STAKE = 50.0
DAY = 86400
HOUR = 3600
BOOT = 2000


def connect():
    con = db.connect()
    build_rank_table(con)
    return con


def windows():
    wins = wf.windows()
    if any(lo % DAY or hi % DAY for lo, hi in wins):
        raise SystemExit("fold boundaries are not UTC midnights; day-level ranking would be wrong")
    return wins


def banned(con):
    b = {r["wallet"] for r in con.execute(
        "SELECT wallet FROM wallet_metrics WHERE is_market_maker=1")}
    b |= {r["wallet"] for r in con.execute(
        "SELECT wallet FROM wallet_metrics WHERE api_completeness IS NOT NULL "
        "AND api_completeness < ?", (config.API_COMPLETENESS_FLOOR,))}
    return b


def build_rank_table(con):
    """Ranking inputs summed per wallet, entry day and settlement day. Fold
    boundaries fall on UTC midnights, so this ranks exactly as the raw positions
    would, without scanning eight million rows for every ranking."""
    con.execute("DROP TABLE IF EXISTS temp.rk")
    con.execute(
        "CREATE TEMP TABLE rk AS "
        "SELECT wallet, CAST(first_ts/86400 AS INTEGER) d, "
        "       CAST(resolution_ts/86400 AS INTEGER) rd, SUM(net_pnl) pnl, COUNT(*) n "
        "FROM positions WHERE resolved=1 AND capital_at_risk>0 "
        "  AND return_per_dollar IS NOT NULL "
        "GROUP BY wallet, d, rd")
    con.execute("CREATE INDEX temp.rk_d ON rk(d)")


def ranked(con, lo, hi, bad, known_by=None):
    """Eligible wallets by net P&L on positions entered in [lo, hi), best first.
    With known_by, only outcomes settled before that moment count."""
    sql = "SELECT wallet, SUM(pnl) pnl FROM rk WHERE d>=? AND d<?"
    args = [lo // DAY, hi // DAY]
    if known_by is not None:
        sql += " AND rd IS NOT NULL AND rd<?"
        args.append(known_by // DAY)
    sql += " GROUP BY wallet HAVING SUM(n)>=?"
    args.append(MIN_POS)
    rows = [(r["wallet"], r["pnl"]) for r in con.execute(sql, args) if r["wallet"] not in bad]
    rows.sort(key=lambda x: x[1], reverse=True)
    return [w for w, _ in rows]


def window_pnl(con, lo, hi):
    return {r["wallet"]: (r["pnl"], r["n"]) for r in con.execute(
        "SELECT wallet, SUM(pnl) pnl, SUM(n) n FROM rk WHERE d>=? AND d<? GROUP BY wallet",
        (lo // DAY, hi // DAY))}


def schedule(wins, every=61, offset=0):
    """Re-rank moments across the test folds. `offset` moves the first re-rank to
    that many days after the start, shifting the whole schedule."""
    start, end = wins[1][0], wins[-1][1]
    first = start + (offset or every) * DAY
    return [start] + list(range(first, end, every * DAY)) + [end]


def copy_rows(con, ws, lo, hi, band=(LO, HI)):
    """The positions the live rule would copy from these wallets."""
    if not ws:
        return []
    q = ",".join("?" * len(ws))
    return [dict(r) for r in con.execute(
        "SELECT p.wallet w, p.token_id tok, p.condition_id cid, p.first_ts ts, "
        "       p.resolution_ts rts, p.net_pnl pnl, p.capital_at_risk cap, "
        "       p.entry_price ep, m.slug slug, m.end_date end_date, m.neg_risk neg_risk "
        "FROM positions p JOIN market_kind k ON k.condition_id=p.condition_id "
        "LEFT JOIN markets m ON m.condition_id=p.condition_id "
        "WHERE p.resolved=1 AND p.first_ts>=? AND p.first_ts<? "
        "  AND p.capital_at_risk>=? AND p.entry_price BETWEEN ? AND ? "
        f"  AND p.wallet IN ({q}) AND k.kind='moneyline'",
        [lo, hi, MIN_STAKE, band[0], band[1]] + list(ws))]


def fold_return(rows):
    c = sum(r["cap"] for r in rows)
    return sum(r["pnl"] for r in rows) / c if c > 0 else None


def summary(folds):
    cap = sum(r["cap"] for rows in folds for r in rows)
    if cap <= 0:
        return None
    fr = [fold_return(rows) for rows in folds]
    have = [x for x in fr if x is not None]
    return {"ret": sum(r["pnl"] for rows in folds for r in rows) / cap, "fold": fr,
            "pos": sum(1 for x in have if x > 0), "nf": len(have), "worst": min(have),
            "n": sum(len(rows) for rows in folds), "cap": cap}


def _clusters(a, b):
    """Per fold, each wallet's (pnl, capital) under policy a, then policy b."""
    out = []
    for ra, rb in zip(a, b):
        cl = {}
        for r in ra:
            d = cl.setdefault(r["w"], [0.0, 0.0, 0.0, 0.0])
            d[0] += r["pnl"]
            d[1] += r["cap"]
        for r in rb:
            d = cl.setdefault(r["w"], [0.0, 0.0, 0.0, 0.0])
            d[2] += r["pnl"]
            d[3] += r["cap"]
        if cl:
            out.append(list(cl.values()))
    return out


def _resample(a, b, iters, seed):
    rng = random.Random(seed)
    cls = _clusters(a, b)
    for _ in range(iters):
        t = [0.0, 0.0, 0.0, 0.0]
        for cl in cls:
            k = len(cl)
            for _ in range(k):
                d = cl[rng.randrange(k)]
                t[0] += d[0]
                t[1] += d[1]
                t[2] += d[2]
                t[3] += d[3]
        yield t


def wallet_ci(folds, iters=BOOT, seed=11):
    """95% interval for the pooled return, resampling whole wallets in each fold."""
    res = sorted(t[0] / t[1] for t in _resample(folds, [[] for _ in folds], iters, seed)
                 if t[1] > 0)
    return res[int(.025 * len(res))], res[int(.975 * len(res))]


def diff_ci(base, alt, iters=BOOT, seed=11):
    """95% interval for return(alt) minus return(base). Both see the same resampled
    wallets, so what the policies share cancels and only the change is measured."""
    res = sorted(t[2] / t[3] - t[0] / t[1] for t in _resample(base, alt, iters, seed)
                 if t[1] > 0 and t[3] > 0)
    return res[int(.025 * len(res))], res[int(.975 * len(res))]


def header(width=46):
    h = (f"{'policy':<{width}}{'return':>8}{'vs live':>9}{'95% CI of change':>18}"
         f"{'beats':>7}{'folds+':>8}{'worst':>9}{'positions':>11}{'capital':>9}")
    return h + "\n" + "-" * len(h)


def line(name, alt, base, width=46, extra=""):
    s, b = summary(alt), summary(base)
    if s is None:
        return f"{name:<{width}}  no positions"
    if alt is base:
        diff = ci = beats = ""
    else:
        pairs = [(x, y) for x, y in zip(s["fold"], b["fold"]) if x is not None and y is not None]
        beats = f"{sum(1 for x, y in pairs if x > y)}/{len(pairs)}"
        lo, hi = diff_ci(base, alt)
        diff = f"{100 * (s['ret'] - b['ret']):+.2f}pp"
        ci = f"[{100 * lo:+.1f}, {100 * hi:+.1f}]"
    return (f"{name:<{width}}{100 * s['ret']:>7.2f}%{diff:>9}{ci:>18}{beats:>7}"
            f"{str(s['pos']) + '/' + str(s['nf']):>8}{100 * s['worst']:>8.2f}%"
            f"{s['n']:>11,}{100 * s['cap'] / b['cap']:>8.0f}%{extra}")
