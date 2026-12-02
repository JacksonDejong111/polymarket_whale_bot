"""How many wallets should be followed? Answered out-of-sample.

RESULT (5-fold walk-forward, live config: band 0.30-0.90, their stake >= $50,
ranked on trailing net P&L). Run 2026-09-10.

  N        pooled   95% CI              folds+   worst fold   ex-best
  1         2.88%   [-15.31, +19.41]      3/3        +0.19%      n/a
  2         7.01%   [ -5.20, +18.97]      5/5        +4.25%   10.49%
  3         9.40%   [ -2.04, +19.99]      5/5        +4.12%    0.17%
  5         8.44%   [ +0.36, +16.26]      5/5        +3.53%    2.49%
  8         9.00%   [ +2.30, +15.62]      5/5        +3.04%    2.31%
  10        9.01%   [ +2.63, +15.35]      5/5        +3.77%    4.87%
  15        8.16%   [ +2.08, +13.90]      5/5        +1.82%    3.41%
  20        4.78%   [ -0.26, +10.03]      4/5        -3.36%    0.13%
  25        3.89%   [ -0.86,  +8.60]      4/5        -3.01%   -0.51%

CONCLUSION: keep 10. Returns form a flat plateau from roughly N=4 to N=15 --
every value in it lands between 7.3% and 9.4% with heavily overlapping intervals,
so nothing inside the plateau is distinguishable from anything else. The edges
are real, though: below 4 the interval swallows zero and the whole result rides
on one wallet per fold (N=3 earns the highest point estimate, 9.40%, and drops to
0.17% once each fold's best wallet is removed), while above 15 genuinely worse
traders enter and the worst fold turns negative.

The tempting read -- "two wallets made 81.5% of P&L, so follow two" -- is
selection on the outcome. Those wallets are top-ranked BECAUSE of the returns
being measured. N=2 ranked out-of-sample returns 7.01%, below N=10, on an
interval that includes zero.

Three alternative rankings were tested at every N. NONE beat the shipped one;
none is adopted:

  --in-band  rank on in-band P&L only.  N=10: 4.33%, 4/5 folds, worst fold
             -11.84%. A wallet's whole book is a larger and quieter sample of
             its skill than the slice we mirror; restricting the ranking throws
             away most of the evidence and picks worse wallets.

  --gated    rank on the full book, but require >= 20 in-band trades to be
             eligible.  N=10: 8.12%, 5/5 folds -- inside the noise of the
             shipped 9.01%, no better on robustness, and it breaks to 4/5 at
             N=12 where the shipped ranking holds to N=15, because gating
             shrinks the pool and forces a deeper reach into it.

  --visible  rank on the full book, but require <= 20% of a wallet's positions
             to have an INVISIBLE entry (a sell we can see with no buy behind
             it, because the data API reports only the taker side of a match
             and this wallet entered with resting orders).  N=10: 8.85%, 5/5
             folds -- and N=1 through N=6 byte-identical to the shipped
             ranking. It binds on 2 of 50 selections across five folds, and
             both times the wallet it removed was marginally better than the
             replacement. The ranking already picks visible wallets unaided:
             median selection is 2.0% invisible, p90 14.1%, worst ever 24.4%,
             against 45.1% for the wallet that prompted the check. Almost
             certainly because a wallet whose entries are mostly invisible
             cannot reconstruct enough resolved positions to clear
             MIN_RESOLVED_POSITIONS, so the existing filter removes it by
             accident. Not adopted as a gate -- but entries-invisible is worth
             REPORTING, since it diagnosed an unfollowable wallet in one number.

The gate was motivated by a real defect: a wallet in the live list has 368
positions in 90 days and ZERO inside the entry band, so its slot can never fire.
The sweep says fixing that is not worth a ranking change -- with the curve flat
from 4 to 15, running an effective 9 instead of 10 costs nothing measurable.

The sweep itself:

The tempting answer comes from looking at who earned the most over the window
just finished and keeping only them. That is selection on the outcome: those
wallets are top-ranked BECAUSE of the returns being measured, so the result is
guaranteed to look good and guaranteed not to repeat. It is the same mistake
that sinks leaderboard copying.

This sweeps N through the existing walk-forward instead. In every fold the
wallets are ranked on the window that just ended and scored on the window that
follows, which the ranking could not see. Everything except N is pinned to the
live bot's configuration, so the output answers the question actually being
asked rather than a nearby one.

Read the stability column before the return column. A high pooled return from
one lucky fold is worth less than a smaller one that repeats, and small N is
exactly where a single fold can dominate.
"""

import sys
import random

import config
from pmlib import db
import walk_forward as wf

# Pinned to what the bot actually runs, so N is the only thing changing.
LIVE = {"metric": "net_pnl", "lo": config.ENTRY_MIN if hasattr(config, "ENTRY_MIN") else 0.30,
        "hi": 0.90, "min_size": 50.0}
NS = [1, 2, 3, 4, 5, 6, 7, 8, 10, 12, 15, 20, 25]
BOOT = 2000
MIN_IN_BAND = 20   # a wallet must actually trade where we copy



def rank_in_band(con, lo, hi, n, cfg):
    """Rank on the trades we would actually COPY, not on everything they do.

    The shipped ranking scores a wallet's whole book while the bot only mirrors
    the 0.30-0.90 band. Nothing forces those to overlap, so a wallet can rank
    highly on profit earned entirely at prices we refuse to trade -- which is
    exactly what put a wallet with 368 positions and zero in-band entries into
    the live list. Ranking on in-band P&L closes that gap.
    """
    agg = con.execute(
        """SELECT p.wallet, SUM(p.net_pnl) pnl, COUNT(*) n
           FROM positions p
           WHERE p.resolved=1 AND p.first_ts>=? AND p.first_ts<?
             AND p.capital_at_risk IS NOT NULL AND p.capital_at_risk>0
             AND p.entry_price>=? AND p.entry_price<? AND p.capital_at_risk>=?
           GROUP BY p.wallet HAVING n >= ?""",
        (lo, hi, cfg["lo"], cfg["hi"], cfg["min_size"], MIN_IN_BAND)).fetchall()
    mm = {r["wallet"] for r in con.execute(
        "SELECT DISTINCT wallet FROM wallet_metrics WHERE is_market_maker=1")}
    bad = {r["wallet"] for r in con.execute(
        "SELECT DISTINCT wallet FROM wallet_metrics WHERE api_completeness IS NOT NULL "
        "AND api_completeness < ?", (config.API_COMPLETENESS_FLOOR,))}
    rows = [r for r in agg if r["wallet"] not in mm and r["wallet"] not in bad]
    rows.sort(key=lambda r: r["pnl"], reverse=True)
    return [r["wallet"] for r in rows[:n]]



def rank_gated(con, lo, hi, n, cfg):
    """Rank on the FULL book, but only among wallets that trade where we copy.

    The two previous variants conflated a ranking metric with an eligibility
    rule. Ranking on in-band P&L alone is worse -- a wallet's whole book is a
    bigger, quieter sample of its skill than the slice we happen to mirror. But
    full-book ranking on its own will happily select a wallet whose profit comes
    entirely from prices we refuse to trade, which is a slot that can never fire.
    Keep the better estimator; drop only the wallets it cannot be acted on for.
    """
    agg = con.execute(
        """SELECT p.wallet, SUM(p.net_pnl) pnl, COUNT(*) n,
                  SUM(CASE WHEN p.entry_price>=? AND p.entry_price<?
                            AND p.capital_at_risk>=? THEN 1 ELSE 0 END) in_band
           FROM positions p
           WHERE p.resolved=1 AND p.first_ts>=? AND p.first_ts<?
             AND p.capital_at_risk IS NOT NULL AND p.capital_at_risk>0
           GROUP BY p.wallet HAVING n >= ?""",
        (cfg["lo"], cfg["hi"], cfg["min_size"], lo, hi,
         config.MIN_RESOLVED_POSITIONS)).fetchall()
    mm = {r["wallet"] for r in con.execute(
        "SELECT DISTINCT wallet FROM wallet_metrics WHERE is_market_maker=1")}
    bad = {r["wallet"] for r in con.execute(
        "SELECT DISTINCT wallet FROM wallet_metrics WHERE api_completeness IS NOT NULL "
        "AND api_completeness < ?", (config.API_COMPLETENESS_FLOOR,))}
    rows = [r for r in agg if r["wallet"] not in mm and r["wallet"] not in bad
            and r["in_band"] >= MIN_IN_BAND]
    rows.sort(key=lambda r: r["pnl"], reverse=True)
    return [r["wallet"] for r in rows[:n]]



MAX_INVISIBLE = 0.20


def rank_visible(con, lo, hi, n, cfg):
    """Full-book ranking, restricted to wallets we can actually follow.

    The data API reports a match from the taker's side only, so a wallet that
    enters with resting limit orders shows up already half-finished: we see them
    selling something we never saw them buy. That is not a scoring problem, it
    is a mechanical one -- an entry we cannot see is an entry we cannot mirror,
    whatever its return.

    Unlike the in-band and gated variants, this screens on copyability rather
    than on performance, and the visibility share is measured INSIDE the ranking
    window so it cannot see the fold being scored.
    """
    vis = {r["wallet"]: r["inv"] for r in con.execute(
        """SELECT wallet, 1.0*SUM(1-has_buy)/COUNT(*) inv
           FROM wallet_token_vis WHERE first_ts>=? AND first_ts<?
           GROUP BY wallet HAVING COUNT(*) >= 20""", (lo, hi))}
    agg = con.execute(
        """SELECT p.wallet, SUM(p.net_pnl) pnl, COUNT(*) n
           FROM positions p
           WHERE p.resolved=1 AND p.first_ts>=? AND p.first_ts<?
             AND p.capital_at_risk IS NOT NULL AND p.capital_at_risk>0
           GROUP BY p.wallet HAVING n >= ?""",
        (lo, hi, config.MIN_RESOLVED_POSITIONS)).fetchall()
    mm = {r["wallet"] for r in con.execute(
        "SELECT DISTINCT wallet FROM wallet_metrics WHERE is_market_maker=1")}
    bad = {r["wallet"] for r in con.execute(
        "SELECT DISTINCT wallet FROM wallet_metrics WHERE api_completeness IS NOT NULL "
        "AND api_completeness < ?", (config.API_COMPLETENESS_FLOOR,))}
    rows = [r for r in agg if r["wallet"] not in mm and r["wallet"] not in bad
            and vis.get(r["wallet"], 1.0) <= MAX_INVISIBLE]
    rows.sort(key=lambda r: r["pnl"], reverse=True)
    return [r["wallet"] for r in rows[:n]]


def fold_positions(con, wallets, lo, hi, cfg):
    if not wallets:
        return []
    q = ",".join("?" * len(wallets))
    return con.execute(
        f"""SELECT net_pnl, capital_at_risk cap FROM positions
            WHERE resolved=1 AND first_ts>=? AND first_ts<? AND capital_at_risk>=?
              AND entry_price>=? AND entry_price<? AND wallet IN ({q})""",
        [lo, hi, cfg["min_size"], cfg["lo"], cfg["hi"]] + list(wallets)).fetchall()


def boot_ci(rows, n=BOOT, seed=7):
    """CI on pooled return per dollar, resampling positions."""
    if not rows:
        return None, None
    rnd = random.Random(seed)
    pairs = [(r["net_pnl"], r["cap"]) for r in rows]
    out = []
    k = len(pairs)
    for _ in range(n):
        s = [pairs[rnd.randrange(k)] for _ in range(k)]
        c = sum(x[1] for x in s)
        if c > 0:
            out.append(sum(x[0] for x in s) / c)
    if not out:
        return None, None
    out.sort()
    return out[int(0.025 * len(out))], out[int(0.975 * len(out))]


IN_BAND = "--in-band" in sys.argv
GATED = "--gated" in sys.argv
VISIBLE = "--visible" in sys.argv


def main():
    con = db.init()
    wins = wf.windows()
    print((f"FULL-BOOK + VISIBILITY GATE (<={MAX_INVISIBLE:.0%} invisible)" if VISIBLE else
           "FULL-BOOK RANKING + IN-BAND GATE" if GATED else
           "IN-BAND RANKING" if IN_BAND else "SHIPPED RANKING (all trades)") + " | "
          + f"walk-forward, {len(wins) - 1} folds, band {LIVE['lo']:.2f}-{LIVE['hi']:.2f}, "
          f"their stake >= ${LIVE['min_size']:.0f}, ranked on trailing net P&L\n")
    print(f"{'N':>3}{'pooled ret':>12}{'95% CI':>20}{'folds +':>9}{'positions':>11}"
          f"{'capital':>13}{'worst fold':>12}{'ex-best':>10}")
    print("-" * 90)
    results = []
    for n in NS:
        allrows, fold_rets, ex_rets = [], [], []
        for i in range(len(wins) - 1):
            tr, te = wins[i], wins[i + 1]
            if VISIBLE:
                ws = rank_visible(con, tr[0], tr[1], n, LIVE)
            elif GATED:
                ws = rank_gated(con, tr[0], tr[1], n, LIVE)
            elif IN_BAND:
                ws = rank_in_band(con, tr[0], tr[1], n, LIVE)
            else:
                ws = wf.rank_wallets(con, tr[0], tr[1], LIVE["metric"], n)
            rows = fold_positions(con, ws, te[0], te[1], LIVE)
            if not rows:
                continue
            allrows += rows
            cap = sum(r["cap"] for r in rows)
            if cap > 0:
                fold_rets.append(sum(r["net_pnl"] for r in rows) / cap)
            _, _, _, _, ex = wf.score(con, ws, te[0], te[1], LIVE)
            if ex is not None:
                ex_rets.append(ex)
        if not allrows:
            continue
        cap = sum(r["cap"] for r in allrows)
        pnl = sum(r["net_pnl"] for r in allrows)
        ret = pnl / cap
        lo_, hi_ = boot_ci(allrows)
        pos = sum(1 for r in fold_rets if r > 0)
        exm = (sum(ex_rets) / len(ex_rets)) if ex_rets else None
        results.append({"n": n, "ret": ret, "lo": lo_, "hi": hi_, "pos": pos,
                        "folds": len(fold_rets), "npos": len(allrows), "cap": cap,
                        "worst": min(fold_rets) if fold_rets else None, "ex": exm})
        print(f"{n:>3}{100 * ret:>11.2f}%"
              f"{f'[{100 * lo_:+.2f}%, {100 * hi_:+.2f}%]':>20}"
              f"{f'{pos}/{len(fold_rets)}':>9}{len(allrows):>11,}{cap:>13,.0f}"
              f"{100 * min(fold_rets):>11.2f}%"
              + (f"{100 * exm:>9.2f}%" if exm is not None else f"{'n/a':>10}"))
    con.close()
    return results


if __name__ == "__main__":
    main()
