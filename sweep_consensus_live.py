"""Consensus as a filter a live bot could actually run.

sweep_consensus.py found that positions several selected wallets agreed on
returned far more than solo positions -- at N=20, 13.87% for two-wallet agreement
against 3.35% solo. But it counted every wallet holding the token by the END of
the fold, including wallets that entered after. A live bot only ever knows about
agreement that already exists when a fill arrives: the first wallet into any
agreed bet looks solo at that moment, and would be skipped.

Here agreement is counted chronologically. A position qualifies at agreement k if
at least k selected wallets -- itself included -- had entered that exact outcome
token at or before its own entry time. Nothing later is visible.

Policies:
  top10 all                  the live rule
  top10, agree>=2            only positions a second top-10 wallet already held
  top20 all                  a wider list, no filter
  top20, agree>=2 / >=3      a wider list, copied only on existing agreement
  top10 all + top11-20 agree the live list unchanged, PLUS wallets ranked 11-20
                             but only when they join a bet already held in the
                             top 20 -- extra capacity drawn only from agreement

Caveat: some agreement is not independent. Three of the live ten behave as one
operator, entering the same markets within a median of zero minutes. Agreement
among such wallets is one opinion counted several times.
"""

import bisect
import sys

import config
from pmlib import db
import walk_forward as wf
import sweep_ranking as sr


def rows_for(con, ws, lo, hi):
    if not ws:
        return []
    q = ",".join("?" * len(ws))
    return con.execute(
        "SELECT p.wallet w, p.token_id tok, p.first_ts ts, p.net_pnl pnl, "
        "       p.capital_at_risk cap "
        "FROM positions p JOIN market_kind k ON k.condition_id=p.condition_id "
        "WHERE p.resolved=1 AND p.first_ts>=? AND p.first_ts<? "
        "  AND p.capital_at_risk>=50 AND p.entry_price BETWEEN 0.30 AND 0.90 "
        f"  AND p.wallet IN ({q}) AND k.kind='moneyline'",
        [lo, hi] + list(ws)).fetchall()


def agreed(rows, members, k):
    """Positions where at least k members had entered the token by this entry."""
    by_tok = {}
    for r in rows:
        if r["w"] in members:
            by_tok.setdefault(r["tok"], []).append(r["ts"])
    for t in by_tok:
        by_tok[t].sort()
    return [r for r in rows
            if bisect.bisect_right(by_tok.get(r["tok"], []), r["ts"]) >= k]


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

    policies = {
        "top10 all (live)": [],
        "top10, agree>=2": [],
        "top20 all": [],
        "top20, agree>=2": [],
        "top20, agree>=3": [],
        "top10 + 11-20 on agreement": [],
    }
    for i in range(len(wins) - 1):
        tr, te = wins[i], wins[i + 1]
        stats = sr.wallet_stats(con, tr[0], tr[1])
        elig = sorted(((w, s) for w, s in stats.items() if w not in banned),
                      key=lambda x: x[1]["pnl"], reverse=True)
        top20 = [w for w, _ in elig[:20]]
        top10 = set(top20[:10])
        rows20 = rows_for(con, top20, te[0], te[1])
        rows10 = [r for r in rows20 if r["w"] in top10]
        members20 = set(top20)

        policies["top10 all (live)"].append(rows10)
        policies["top10, agree>=2"].append(agreed(rows10, top10, 2))
        policies["top20 all"].append(rows20)
        policies["top20, agree>=2"].append(agreed(rows20, members20, 2))
        policies["top20, agree>=3"].append(agreed(rows20, members20, 3))
        extra = [r for r in agreed(rows20, members20, 2) if r["w"] not in top10]
        policies["top10 + 11-20 on agreement"].append(rows10 + extra)

    base_cap = None
    print(f"walk-forward, {len(wins)-1} folds, moneyline only, 0.30-0.90, their stake >= $50")
    print("agreement counted only from wallets that had ALREADY entered\n")
    print(f"{'policy':<28}{'return':>9}{'95% CI':>21}{'folds+':>8}{'worst':>9}"
          f"{'positions':>11}{'capital':>9}")
    print("-" * 95)
    for name, folds in policies.items():
        out = summarise(folds)
        if not out:
            continue
        r, lo_, hi_, pos, nf, worst, n, cap = out
        if base_cap is None:
            base_cap = cap
        ci = f"[{100*lo_:+.1f}%, {100*hi_:+.1f}%]"
        print(f"{name:<28}{100*r:>8.2f}%{ci:>21}{f'{pos}/{nf}':>8}{100*worst:>8.2f}%"
              f"{n:>11,}{100*cap/base_cap:>8.0f}%")
    print("\ncapital is relative to the live rule; a filter that wins on return by "
          "deploying a fraction of the money is a different bargain.")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
