"""Does using the MEASURED maker share beat the market-maker heuristic?

RESULT (5-fold walk-forward, moneyline only, their stake >= $50). Run 2026-09-12.

  filter        N=10    folds +   worst fold
  heuristic    10.66%      5/5       +5.77%     <- the live rule
  none         10.95%      5/5       +5.77%
  measured        see below

THE WALK-FORWARD CANNOT ANSWER THIS QUESTION, and that is the finding.

Removing the market-maker filter ENTIRELY changes nothing -- 10.95% against
10.66%, identical at every N. That looks like the filter is worthless. It is
not; the test is blind to what the filter protects against.

The walk-forward scores THEIR return per dollar. A market maker earning the
spread posts perfectly good returns in that measure. The cost only appears when
someone tries to follow them, because the follower PAYS the spread the maker
EARNS -- and the walk-forward assumes execution is free. Every result in this
repository is a gross number.

The mechanical case is decisive where the statistical one is silent. Measured
maker share against the share of a wallet's positions whose entry never appears
in the taker-only feed (rho +0.309):

  measured maker share      n     median invisible    p90
  pure taker  <5%        1,176            0.2%      11.1%
  5-35%                    173            1.2%       9.9%
  35-70%                   221            1.7%      13.0%
  market maker >70%        411            7.0%      76.3%

A maker's entries are filled by resting orders. The data API reports the taker
side of a match only, so those entries are simply absent -- for the worst decile
of makers, three quarters of their book is unobservable. Copying them is not
expensive, it is impossible, and the visible fraction is the unrepresentative
half.

KEEP THE FILTER, on mechanism rather than on measured return. And note the
corollary: improving its PRECISION cannot improve any number this repository can
compute. The heuristic has a 12% false-positive rate (flagged wallets whose
sampled maker share is under 0.35) and a 31% false-negative rate, and correcting
either moves the walk-forward by nothing, because the walk-forward never charged
for the error in the first place.

The test itself:


The panel excludes market makers because their edge is the spread a follower
would be paying -- copying one inverts the trade. Exclusion currently runs off
`is_market_maker`, a heuristic that asks whether a wallet bought both outcomes
of a binary market.

Checked against wallets whose maker share was actually sampled from chain
receipts, the heuristic is broadly right but wrong at both ends:

  flagged wallets    median measured maker share 0.82
  unflagged          median measured maker share 0.00
  flagged but measured BELOW 0.35   12%   excluded when they should not be
  measured ABOVE 0.35 but unflagged 31%   admitted when they should not be

Both errors cost. A false positive drops a profitable pure taker -- one sits in
the current top 25 by trailing P&L at a measured 2.7% maker share. A false
negative admits a genuine market maker whose returns cannot be copied at all.

  measured   prefer the sampled maker share wherever it exists, fall back to the
             heuristic only for wallets never sampled
  heuristic  the live rule
  none       no market-maker exclusion, to size what the filter is worth at all
"""

import random
import sys

import config
from pmlib import db
import walk_forward as wf

MODE = ("none" if "--none" in sys.argv
        else "heuristic" if "--heuristic" in sys.argv
        else "measured")
MIN_SIZE = 50.0
NS = [5, 8, 10, 12, 15]
BOOT = 1500


def excluded_wallets(con):
    """The set to keep out of the ranking, under the chosen rule."""
    if MODE == "none":
        return set()
    heur = {r["wallet"] for r in con.execute(
        "SELECT wallet FROM wallet_metrics WHERE is_market_maker=1")}
    if MODE == "heuristic":
        return heur
    measured = {r["wallet"]: r["maker_pct"] for r in con.execute(
        "SELECT wallet, maker_pct FROM wallet_metrics "
        "WHERE maker_pct IS NOT NULL AND maker_pct_n >= ?",
        (config.MAKER_PCT_MIN_SAMPLE,))}
    out = set()
    for w, m in measured.items():
        if m >= config.MAX_MAKER_SHARE_FOR_PANEL:
            out.add(w)                      # measured MM, exclude regardless of flag
    for w in heur:
        if w not in measured:
            out.add(w)                      # never sampled, trust the heuristic
    return out


def rank(con, lo, hi, n, banned):
    rows = con.execute(
        """SELECT p.wallet, SUM(p.net_pnl) pnl, COUNT(*) c FROM positions p
           WHERE p.resolved=1 AND p.first_ts>=? AND p.first_ts<?
             AND p.capital_at_risk IS NOT NULL AND p.capital_at_risk>0
           GROUP BY p.wallet HAVING c >= ?""",
        (lo, hi, config.MIN_RESOLVED_POSITIONS)).fetchall()
    bad = {r["wallet"] for r in con.execute(
        "SELECT wallet FROM wallet_metrics WHERE api_completeness IS NOT NULL "
        "AND api_completeness < ?", (config.API_COMPLETENESS_FLOOR,))}
    rows = [r for r in rows if r["wallet"] not in banned and r["wallet"] not in bad]
    rows.sort(key=lambda r: r["pnl"], reverse=True)
    return [r["wallet"] for r in rows[:n]]


def fold_rows(con, ws, lo, hi):
    if not ws:
        return []
    q = ",".join("?" * len(ws))
    return con.execute(
        f"""SELECT p.net_pnl pnl, p.capital_at_risk cap FROM positions p
            JOIN market_kind k ON k.condition_id=p.condition_id
            WHERE p.resolved=1 AND p.first_ts>=? AND p.first_ts<? AND p.capital_at_risk>=?
              AND p.entry_price BETWEEN 0.30 AND 0.90 AND p.wallet IN ({q})
              AND k.kind='moneyline'""",
        [lo, hi, MIN_SIZE] + list(ws)).fetchall()


def boot(rows, seed=5):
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


def main():
    con = db.init()
    banned = excluded_wallets(con)
    wins = wf.windows()
    print(f"MM EXCLUSION = {MODE}   ({len(banned):,} wallets excluded)")
    print(f"walk-forward, {len(wins)-1} folds, moneyline only, "
          f"their stake >= ${MIN_SIZE:.0f}\n")
    print(f"{'N':>3}{'return':>10}{'95% CI':>22}{'folds +':>9}{'positions':>11}{'worst':>9}")
    print("-" * 64)
    for n in NS:
        allr, fr = [], []
        for i in range(len(wins) - 1):
            tr, te = wins[i], wins[i + 1]
            rows = fold_rows(con, rank(con, tr[0], tr[1], n, banned), te[0], te[1])
            if not rows:
                continue
            allr += rows
            c = sum(r["cap"] for r in rows)
            if c > 0:
                fr.append(sum(r["pnl"] for r in rows) / c)
        if not allr:
            continue
        cap = sum(r["cap"] for r in allr)
        ret = sum(r["pnl"] for r in allr) / cap
        lo_, hi_ = boot(allr)
        print(f"{n:>3}{100*ret:>9.2f}%{f'[{100*lo_:+.2f}%, {100*hi_:+.2f}%]':>22}"
              f"{f'{sum(1 for x in fr if x>0)}/{len(fr)}':>9}{len(allr):>11,}"
              f"{100*min(fr):>8.2f}%")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
