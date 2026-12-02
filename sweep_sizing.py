"""How should a copied trade be sized -- proportional, flat, or something between?

RESULT (5-fold walk-forward, moneyline only, their stake >= $50, matched
capital). Run 2026-09-12.

  policy               return  folds +  worst fold  largest bet  effective bets
  linear (live)        10.66%      5/5       5.77%         9.8%           69
  sqrt                  4.00%      5/5       0.49%         1.8%          320
  flat                  0.40%      3/5      -5.34%         0.2%          578
  log                   0.87%      2/5      -3.19%         0.3%          553
  capped 5x median      3.07%      3/5      -3.97%         0.6%          300

CONCLUSION: keep mirroring their size. Proportional wins on return AND on
consistency -- best worst-fold of any policy, and the only ones that never lose
a fold are linear and sqrt. Flattening the sizing costs roughly two thirds of
the return.

WHY, and it is not what the correlation suggested. Return per dollar barely
varies WITH bet size among their larger bets (Spearman rho 0.034), which was
read earlier as "concentration buys nothing". That reading was wrong. The
gradient is not inside the big bets, it is between small and large: their
smallest decile returns 5.76% against ~13% above it. Mirroring their size
therefore acts as a quality filter, automatically underweighting their weakest
trades. Flat sizing hands a $50 bet the same weight as a $2,900 bet and buys the
bad half of their book.

THE COST IS REAL CONCENTRATION. The largest single position averages 9.8% of a
fold's capital and the book behaves like ~69 equal bets, not the 578 flat sizing
would give. Live, that shows up starkly: two days in, a single Dota position was
78% of all gains. That is what a 69-effective-bet portfolio looks like over 20
trades, and it is the price of the returns rather than a fault in the rule.

An earlier IN-SAMPLE pass over 90 days had flat scoring highest ($24,212 against
linear's $16,880) and was nearly adopted. It does not survive walk-forward.

The test itself:


The live rule mirrors their stake: 3% of whatever they bet. That concentrates
risk in their largest bets, which would be right if their big bets were their
good ones. They are not: return per dollar barely varies with bet size
(Spearman rho 0.034 over 90 days). So proportional sizing buys concentration
without buying expected return.

Policies are compared at MATCHED CAPITAL -- each is scaled so the same total
dollars are deployed across the fold -- otherwise the comparison just rewards
whichever policy happens to bet more. Walk-forward, so the sizing rule is never
fitted on the window it is scored on (none of these are fitted at all; they are
fixed functional forms).

  linear   k * stake          the live rule
  sqrt     k * sqrt(stake)    dampened conviction
  flat     k                  ignore their size entirely
  log      k * ln(1 + stake)  strongly dampened
  capped   min(k * stake, C)  linear with a ceiling, as live config does
"""

import math
import sys

import config
from pmlib import db
import walk_forward as wf

MIN_SIZE = 50.0
N_WALLETS = 10
POLICIES = {
    "linear (live)": lambda s: s,
    "sqrt": lambda s: math.sqrt(s),
    "flat": lambda s: 1.0,
    "log": lambda s: math.log1p(s),
    "capped 5x median": None,      # filled in per fold
}


def fold_rows(con, wallets, lo, hi):
    if not wallets:
        return []
    q = ",".join("?" * len(wallets))
    return con.execute(
        f"""SELECT p.capital_at_risk cap, p.return_per_dollar rpd
            FROM positions p JOIN market_kind k ON k.condition_id=p.condition_id
            WHERE p.resolved=1 AND p.first_ts>=? AND p.first_ts<? AND p.capital_at_risk>=?
              AND p.entry_price BETWEEN 0.30 AND 0.90 AND p.wallet IN ({q})
              AND p.return_per_dollar IS NOT NULL AND k.kind='moneyline'""",
        [lo, hi, MIN_SIZE] + list(wallets)).fetchall()


def apply(rows, f, budget):
    """Size every position by f(their stake), scaled so the total spend == budget."""
    raw = [f(r["cap"]) for r in rows]
    tot = sum(raw)
    if tot <= 0:
        return None
    scale = budget / tot
    stakes = [x * scale for x in raw]
    pnl = sum(s * r["rpd"] for s, r in zip(stakes, rows))
    top = max(stakes) / budget if budget else 0
    # Herfindahl: 1/HHI is the effective number of independent bets
    hhi = sum((s / budget) ** 2 for s in stakes)
    return pnl / budget, top, (1 / hhi if hhi else 0)


def main():
    con = db.init()
    wins = wf.windows()
    agg = {k: [0.0, 0.0, [], []] for k in POLICIES}   # pnl, budget, tops, effn
    fold_ret = {k: [] for k in POLICIES}
    for i in range(len(wins) - 1):
        tr, te = wins[i], wins[i + 1]
        ws = wf.rank_wallets(con, tr[0], tr[1], "net_pnl", N_WALLETS)
        rows = fold_rows(con, ws, te[0], te[1])
        if len(rows) < 50:
            continue
        budget = sum(r["cap"] for r in rows) * 0.03      # same dollars for everyone
        med = sorted(r["cap"] for r in rows)[len(rows) // 2]
        for name in POLICIES:
            f = POLICIES[name] or (lambda s, m=med: min(s, 5 * m))
            out = apply(rows, f, budget)
            if not out:
                continue
            ret, top, effn = out
            agg[name][0] += ret * budget
            agg[name][1] += budget
            agg[name][2].append(top)
            agg[name][3].append(effn)
            fold_ret[name].append(ret)
    print(f"walk-forward, {len(wins)-1} folds, moneyline only, "
          f"their stake >= ${MIN_SIZE:.0f}, matched capital\n")
    print(f"{'policy':<18}{'return':>9}{'folds +':>9}{'worst fold':>12}"
          f"{'largest bet':>13}{'effective bets':>16}")
    print("-" * 77)
    for name, (pnl, bud, tops, effn) in agg.items():
        if not bud:
            continue
        fr = fold_ret[name]
        print(f"{name:<18}{100*pnl/bud:>8.2f}%"
              f"{f'{sum(1 for x in fr if x>0)}/{len(fr)}':>9}{100*min(fr):>11.2f}%"
              f"{100*sum(tops)/len(tops):>12.1f}%{sum(effn)/len(effn):>15.0f}")
    print("\nlargest bet = mean share of a fold's capital in its single biggest position")
    print("effective bets = 1/Herfindahl, the number of equal-sized bets this is "
          "equivalent to")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
