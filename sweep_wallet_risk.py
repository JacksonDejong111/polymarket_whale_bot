"""Do wallet-level risk rules help: capping a wallet's share, or benching a cold one?

Two of the worst moments of the live paper run were wallet-shaped rather than
trade-shaped. One Dota wallet carried more than half of all copied capital, and a
wallet on a losing streak kept being followed into more losses. Both suggest an
obvious rule. Both are tested here without hindsight.

PER-WALLET CAPITAL CAP -- no selected wallet may hold more than X of copied
capital. The scaling factors are fixed from each wallet's share in the RANKING
window, before the fold is scored, then applied to that wallet's positions in
the fold. (Setting them from the fold's own capital would use information not
available at entry.)

LOSING-STREAK COOLDOWN -- skip a wallet's new entry if its K most recent RESOLVED
copyable positions were all losses, and resume as soon as one wins. "Resolved"
means resolved strictly before the new entry's timestamp, and the history carries
in from the ranking window, so the rule only ever uses what was knowable.

Prior: both probably cost return. Capping individual positions did, because a
wallet's largest bets carry its edge; a losing streak of a few trades is routine
variance for a portfolio of favourites -- 35% of 54-trade runs finish negative.
But these are the risk rules a drawdown naturally points toward, so they are
worth settling.
"""

import bisect
import sys

import config
from pmlib import db
import walk_forward as wf
import sweep_ranking as sr

CAPS = [None, 0.50, 0.40, 0.30, 0.20, 0.15]
STREAKS = [None, 2, 3, 4, 5, 7]


def rows_for(con, ws, lo, hi):
    if not ws:
        return []
    q = ",".join("?" * len(ws))
    return con.execute(
        "SELECT p.wallet w, p.net_pnl pnl, p.capital_at_risk cap, "
        "       p.first_ts ts, p.resolution_ts rts "
        "FROM positions p JOIN market_kind k ON k.condition_id=p.condition_id "
        "WHERE p.resolved=1 AND p.first_ts>=? AND p.first_ts<? "
        "  AND p.capital_at_risk>=50 AND p.entry_price BETWEEN 0.30 AND 0.90 "
        f"  AND p.wallet IN ({q}) AND k.kind='moneyline'",
        [lo, hi] + list(ws)).fetchall()


def cap_factors(train_rows, limit):
    """Per-wallet scale so no wallet exceeds `limit` of total, set from the
    ranking window. Iterated because scaling one wallet changes the total."""
    capw = {}
    for r in train_rows:
        capw[r["w"]] = capw.get(r["w"], 0.0) + r["cap"]
    f = {w: 1.0 for w in capw}
    if limit is None or not capw:
        return f
    for _ in range(50):
        weighted = {w: capw[w] * f[w] for w in capw}
        total = sum(weighted.values())
        if total <= 0:
            break
        over = [w for w, v in weighted.items() if v / total > limit + 1e-9]
        if not over:
            break
        for w in over:
            f[w] *= (limit * total) / weighted[w]
    return f


def apply_streak(history, test_rows, k):
    """Drop entries made while the wallet's last k resolved positions were all
    losses. `history` includes ranking-window positions so a streak can carry
    into the fold."""
    if k is None:
        return list(test_rows)
    by_w = {}
    for r in history:
        if r["rts"] is not None:
            by_w.setdefault(r["w"], []).append((r["rts"], r["pnl"]))
    for w in by_w:
        by_w[w].sort()
    keys = {w: [t for t, _ in v] for w, v in by_w.items()}
    kept = []
    for r in test_rows:
        hist = by_w.get(r["w"], [])
        n = bisect.bisect_left(keys.get(r["w"], []), r["ts"])
        recent = hist[max(0, n - k):n]
        if len(recent) == k and all(p < 0 for _, p in recent):
            continue
        kept.append(r)
    return kept


def summarise(folds):
    allr = [r for rows in folds for r in rows]
    if not allr:
        return None
    fr = []
    for rows in folds:
        c = sum(r["cap"] for r in rows)
        if c > 0:
            fr.append(sum(r["pnl"] for r in rows) / c)
    cap = sum(r["cap"] for r in allr)
    lo_, hi_ = sr.boot(allr)
    return (sum(r["pnl"] for r in allr) / cap, lo_, hi_,
            sum(1 for x in fr if x > 0), len(fr), min(fr), len(allr), cap)


def main():
    con = db.connect()
    wins = wf.windows()
    banned = {r["wallet"] for r in con.execute(
        "SELECT wallet FROM wallet_metrics WHERE is_market_maker=1")}
    banned |= {r["wallet"] for r in con.execute(
        "SELECT wallet FROM wallet_metrics WHERE api_completeness IS NOT NULL "
        "AND api_completeness < ?", (config.API_COMPLETENESS_FLOOR,))}

    fold_data = []
    for i in range(len(wins) - 1):
        tr, te = wins[i], wins[i + 1]
        ws = sr.pick_ranked(sr.wallet_stats(con, tr[0], tr[1]), banned,
                            sr.METRICS["net_pnl (live)"])
        fold_data.append((rows_for(con, ws, tr[0], tr[1]), rows_for(con, ws, te[0], te[1])))

    print(f"walk-forward, {len(wins)-1} folds, top {sr.N}, moneyline only, 0.30-0.90\n")

    print("PER-WALLET CAPITAL CAP (limits fixed from the ranking window)")
    print(f"{'max share':>10}{'return':>9}{'95% CI':>21}{'folds+':>8}{'worst':>9}"
          f"{'largest wallet in fold':>24}")
    print("-" * 81)
    for limit in CAPS:
        folds, largest = [], []
        for train, test in fold_data:
            f = cap_factors(train, limit)
            scaled = [{"pnl": r["pnl"] * f.get(r["w"], 1.0),
                       "cap": r["cap"] * f.get(r["w"], 1.0),
                       "w": r["w"]} for r in test]
            folds.append(scaled)
            tot = sum(x["cap"] for x in scaled)
            if tot > 0:
                per = {}
                for x in scaled:
                    per[x["w"]] = per.get(x["w"], 0.0) + x["cap"]
                largest.append(max(per.values()) / tot)
        out = summarise(folds)
        if not out:
            continue
        r, lo_, hi_, pos, nf, worst, n, capsum = out
        lab = "none" if limit is None else f"{100*limit:.0f}%"
        ci = f"[{100*lo_:+.1f}%, {100*hi_:+.1f}%]"
        print(f"{lab:>10}{100*r:>8.2f}%{ci:>21}{f'{pos}/{nf}':>8}{100*worst:>8.2f}%"
              f"{100*sum(largest)/len(largest):>23.1f}%")

    print("\nLOSING-STREAK COOLDOWN (skip a wallet after K straight resolved losses)")
    print(f"{'K':>10}{'return':>9}{'95% CI':>21}{'folds+':>8}{'worst':>9}"
          f"{'positions':>11}{'kept':>8}")
    print("-" * 76)
    base_n = sum(len(test) for _, test in fold_data)
    for k in STREAKS:
        folds = [apply_streak(list(train) + list(test), test, k) for train, test in fold_data]
        out = summarise(folds)
        if not out:
            continue
        r, lo_, hi_, pos, nf, worst, n, capsum = out
        lab = "none" if k is None else str(k)
        ci = f"[{100*lo_:+.1f}%, {100*hi_:+.1f}%]"
        print(f"{lab:>10}{100*r:>8.2f}%{ci:>21}{f'{pos}/{nf}':>8}{100*worst:>8.2f}%"
              f"{n:>11,}{100*n/base_n:>7.0f}%")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
