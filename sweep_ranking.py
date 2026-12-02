"""Which wallet-ranking rule actually predicts the next window?

The live rule is trailing net P&L -- the metric a leaderboard shows. The gate
analysis suggested that is among the WORST predictors and that the t-statistic
is far better, but the +9.01% walk-forward was built on net P&L and the
alternatives were never tested end to end. This does that.

Every metric is computed strictly inside the ranking window and scored on the
window that follows, so none can see what it is judged on. Scoring is pinned to
the live configuration: top 10, moneyline only, entry band 0.30-0.90, their
stake >= $50, capital-weighted return.

RANKING METRICS -- score each wallet on its own, take the best ten:

  net_pnl       total profit in the window (the live rule)
  ret           profit per dollar at risk
  t_stat        mean return per dollar over its standard error: skill vs noise
  sharpe        mean return per dollar over its standard deviation
  win_rate      share of positions that resolved their way
  pnl_per_day   profit per day active
  log_pnl       profit dampened so one enormous wallet cannot dominate
  consistency   profitable in BOTH halves of the window, then by P&L
  low_concentration  as consistency, but penalising wallets whose profit is
                one trade
  activity      most positions, ignoring profit -- a control
  random        a control that should lose to everything

COMBINATION RULES -- choose a SET rather than ten independent picks:

  decorrelated      greedily take the best-ranked wallet that does not trade the
                    same markets as one already chosen. Three of the live ten
                    enter identical markets within a median of ZERO minutes, so
                    the current list holds about eight independent signals.
  category spread   cap how many of the ten may share a dominant category.
"""

import math
import random
import statistics as st
import sys

import config
from pmlib import db
import walk_forward as wf

MIN_SIZE = 50.0
N = 10
MIN_POS = config.MIN_RESOLVED_POSITIONS
BOOT = 1200


def wallet_stats(con, lo, hi):
    """Everything a ranking rule might want, measured inside [lo,hi) only."""
    rows = con.execute(
        """SELECT p.wallet, p.capital_at_risk cap, p.net_pnl pnl,
                  p.return_per_dollar rpd, p.first_ts ts, p.condition_id cid,
                  m.category cat
           FROM positions p LEFT JOIN markets m ON m.condition_id=p.condition_id
           WHERE p.resolved=1 AND p.first_ts>=? AND p.first_ts<?
             AND p.capital_at_risk>0 AND p.return_per_dollar IS NOT NULL""",
        (lo, hi)).fetchall()
    by = {}
    for r in rows:
        by.setdefault(r["wallet"], []).append(r)
    mid = (lo + hi) / 2
    days = max((hi - lo) / 86400.0, 1)
    out = {}
    for w, g in by.items():
        if len(g) < MIN_POS:
            continue
        cap = sum(x["cap"] for x in g)
        pnl = sum(x["pnl"] for x in g)
        rets = [x["rpd"] for x in g]
        n = len(g)
        sd = st.pstdev(rets) if n > 1 else 0.0
        mean = sum(rets) / n
        wins = sum(1 for x in rets if x > 0)
        gains = sorted((x["pnl"] for x in g if x["pnl"] > 0), reverse=True)
        tot_gain = sum(gains)
        top1 = (gains[0] / tot_gain) if gains and tot_gain > 0 else 1.0
        h1 = sum(x["pnl"] for x in g if x["ts"] < mid)
        h2 = sum(x["pnl"] for x in g if x["ts"] >= mid)
        cats = {}
        for x in g:
            k = x["cat"] or "?"
            cats[k] = cats.get(k, 0) + x["cap"]
        out[w] = {
            "n": n, "cap": cap, "pnl": pnl,
            "ret": pnl / cap if cap else 0.0,
            "mean": mean, "sd": sd,
            "t_stat": (mean / (sd / math.sqrt(n))) if sd > 0 and n > 1 else 0.0,
            "sharpe": (mean / sd) if sd > 0 else 0.0,
            "win_rate": wins / n,
            "pnl_per_day": pnl / days,
            "log_pnl": math.copysign(math.log1p(abs(pnl)), pnl),
            "both_halves": 1 if (h1 > 0 and h2 > 0) else 0,
            "top1": top1,
            "cats": cats,
            "markets": set(x["cid"] for x in g),
        }
    return out


METRICS = {
    "net_pnl (live)":    lambda s: s["pnl"],
    "ret":               lambda s: s["ret"],
    "t_stat":            lambda s: s["t_stat"],
    "sharpe":            lambda s: s["sharpe"],
    "win_rate":          lambda s: s["win_rate"],
    "pnl_per_day":       lambda s: s["pnl_per_day"],
    "log_pnl":           lambda s: s["log_pnl"],
    "consistency":       lambda s: (s["both_halves"], s["pnl"]),
    "low_concentration": lambda s: (s["both_halves"], -s["top1"], s["pnl"]),
    "activity":          lambda s: s["n"],
    # Ratio metrics pick statistically confident but tiny wallets: t_stat alone
    # returned 123 positions across 3 of 5 folds. Requiring real activity keeps
    # their signal while making it deployable.
    "t_stat, n>=100":    lambda s: (1 if s["n"] >= 100 else 0, s["t_stat"]),
    "t_stat, n>=250":    lambda s: (1 if s["n"] >= 250 else 0, s["t_stat"]),
    "sharpe, n>=100":    lambda s: (1 if s["n"] >= 100 else 0, s["sharpe"]),
    "win_rate, n>=100":  lambda s: (1 if s["n"] >= 100 else 0, s["win_rate"]),
    "t_stat x capital":  lambda s: s["t_stat"] * math.sqrt(max(s["cap"], 0.0)),
    "ret, cap>=50k":     lambda s: (1 if s["cap"] >= 50000 else 0, s["ret"]),
    "ret x sqrt(cap)":   lambda s: s["ret"] * math.sqrt(max(s["cap"], 0.0)),
}


def pick_ranked(stats, banned, key):
    elig = [(w, s) for w, s in stats.items() if w not in banned]
    elig.sort(key=lambda x: key(x[1]), reverse=True)
    return [w for w, _ in elig[:N]]


def pick_random(stats, banned, seed):
    elig = [w for w in stats if w not in banned]
    return random.Random(seed).sample(elig, min(N, len(elig)))


def pick_decorrelated(stats, banned, key, overlap=0.30):
    """Best-ranked wallet not already represented by one that is chosen."""
    elig = [(w, s) for w, s in stats.items() if w not in banned]
    elig.sort(key=lambda x: key(x[1]), reverse=True)
    chosen, mkts = [], []
    for w, s in elig:
        if len(chosen) >= N:
            break
        dup = False
        for m in mkts:
            denom = max(min(len(s["markets"]), len(m)), 1)
            if len(s["markets"] & m) / denom > overlap:
                dup = True
                break
        if not dup:
            chosen.append(w)
            mkts.append(s["markets"])
    for w, _ in elig:                      # top up if the rule was too strict
        if len(chosen) >= N:
            break
        if w not in chosen:
            chosen.append(w)
    return chosen


def pick_category_spread(stats, banned, key, max_per_cat=4):
    elig = [(w, s) for w, s in stats.items() if w not in banned]
    elig.sort(key=lambda x: key(x[1]), reverse=True)
    chosen, used = [], {}
    for w, s in elig:
        if len(chosen) >= N:
            break
        top = max(s["cats"], key=s["cats"].get) if s["cats"] else "?"
        if used.get(top, 0) >= max_per_cat:
            continue
        chosen.append(w)
        used[top] = used.get(top, 0) + 1
    for w, _ in elig:
        if len(chosen) >= N:
            break
        if w not in chosen:
            chosen.append(w)
    return chosen


def score(con, ws, lo, hi):
    if not ws:
        return []
    q = ",".join("?" * len(ws))
    return con.execute(
        "SELECT p.net_pnl pnl, p.capital_at_risk cap FROM positions p "
        "JOIN market_kind k ON k.condition_id=p.condition_id "
        "WHERE p.resolved=1 AND p.first_ts>=? AND p.first_ts<? "
        "  AND p.capital_at_risk>=? AND p.entry_price BETWEEN 0.30 AND 0.90 "
        f"  AND p.wallet IN ({q}) AND k.kind='moneyline'",
        [lo, hi, MIN_SIZE] + list(ws)).fetchall()


def boot(rows, seed=3):
    if not rows:
        return None, None
    r = random.Random(seed)
    pr = [(x["pnl"], x["cap"]) for x in rows]
    out = []
    for _ in range(BOOT):
        s = [pr[r.randrange(len(pr))] for _ in range(len(pr))]
        c = sum(x[1] for x in s)
        if c > 0:
            out.append(sum(x[0] for x in s) / c)
    out.sort()
    return out[int(.025 * len(out))], out[int(.975 * len(out))]


def evaluate(con, wins, chooser, banned):
    allr, fr = [], []
    for i in range(len(wins) - 1):
        tr, te = wins[i], wins[i + 1]
        stats = wallet_stats(con, tr[0], tr[1])
        rows = score(con, chooser(stats, banned, i), te[0], te[1])
        if not rows:
            continue
        allr += rows
        c = sum(r["cap"] for r in rows)
        if c > 0:
            fr.append(sum(r["pnl"] for r in rows) / c)
    if not allr:
        return None
    cap = sum(r["cap"] for r in allr)
    ret = sum(r["pnl"] for r in allr) / cap
    lo_, hi_ = boot(allr)
    return ret, lo_, hi_, sum(1 for x in fr if x > 0), len(fr), min(fr), len(allr)


def main():
    con = db.init()
    wins = wf.windows()
    banned = set(r["wallet"] for r in con.execute(
        "SELECT wallet FROM wallet_metrics WHERE is_market_maker=1"))
    banned |= set(r["wallet"] for r in con.execute(
        "SELECT wallet FROM wallet_metrics WHERE api_completeness IS NOT NULL "
        "AND api_completeness < ?", (config.API_COMPLETENESS_FLOOR,)))
    print(f"walk-forward, {len(wins)-1} folds, top {N}, moneyline only, "
          f"their stake >= ${MIN_SIZE:.0f}")
    print(f"{len(banned):,} wallets excluded as market-maker or incomplete\n")
    print(f"{'ranking rule':<26}{'return':>9}{'95% CI':>21}{'folds+':>8}"
          f"{'worst':>9}{'positions':>11}")
    print("-" * 84)

    results = []
    for name, key in METRICS.items():
        out = evaluate(con, wins, lambda s, b, i, k=key: pick_ranked(s, b, k), banned)
        if out:
            results.append((name, out))
    out = evaluate(con, wins, lambda s, b, i: pick_random(s, b, 100 + i), banned)
    if out:
        results.append(("random (control)", out))

    pnl_key = METRICS["net_pnl (live)"]
    t_key = METRICS["t_stat"]
    for label, key in (("decorrelated x net_pnl", pnl_key),
                       ("decorrelated x t_stat", t_key)):
        out = evaluate(con, wins,
                       lambda s, b, i, k=key: pick_decorrelated(s, b, k), banned)
        if out:
            results.append((label, out))
    out = evaluate(con, wins,
                   lambda s, b, i: pick_category_spread(s, b, pnl_key), banned)
    if out:
        results.append(("category spread x net_pnl", out))

    results.sort(key=lambda x: -x[1][0])
    for name, (ret, lo_, hi_, pos, nf, worst, n) in results:
        ci = f"[{100*lo_:+.1f}%, {100*hi_:+.1f}%]"
        print(f"{name:<26}{100*ret:>8.2f}%{ci:>21}{f'{pos}/{nf}':>8}"
              f"{100*worst:>8.2f}%{n:>11,}")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
