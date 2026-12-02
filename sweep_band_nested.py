"""Would re-tuning the entry band have helped -- decided WITHOUT hindsight?

sweep_band_moneyline.py found every top band starting at 0.25, with 0.25-0.90
beating the live 0.30-0.90 by 2.3pp. Two reasons not to trust that as it stands:

  - It is the best of 42 bands, chosen using every fold. The best of many
    candidates beats a fixed one even when none is truly better.
  - It is a spike, not a slope. Bands starting at 0.20 did not reach the top
    twelve, so trades priced 0.20-0.25 look bad while 0.25-0.30 look good.
    Adjacent five-cent slices flipping sign that sharply is the shape of a
    result fitted to particular trades.

Two lookahead-free policies are compared with the fixed live band:

  fixed        0.30-0.90 every fold (the live rule)
  train_best   the band that maximised the SELECTED wallets' capital-weighted
               return inside their own ranking window, then applied to the fold
  prior_best   the band that maximised our COPIED return over all earlier test
               folds combined -- what a running ledger would have shown. The
               first fold has no history and uses the fixed band.

A band is only eligible if it keeps at least MIN_COVERAGE of the positions the
widest band would, so neither policy can pick a sliver that happens to have won.

The slice table underneath shows each five-cent price range on its own, per
fold, to answer whether 0.25-0.30 is consistently good or a single lucky fold.
"""

import sys

import config
from pmlib import db
import walk_forward as wf
import sweep_ranking as sr

LOS = [0.10, 0.20, 0.25, 0.30, 0.35, 0.40, 0.50]
HIS = [0.70, 0.80, 0.85, 0.90, 0.95, 0.98]
FIXED = (0.30, 0.90)
MIN_COVERAGE = 0.50
SLICES = [(0.15, 0.20), (0.20, 0.25), (0.25, 0.30), (0.30, 0.35), (0.35, 0.40),
          (0.80, 0.85), (0.85, 0.90), (0.90, 0.95), (0.95, 0.99)]


def rows_for(con, ws, lo, hi):
    if not ws:
        return []
    q = ",".join("?" * len(ws))
    return con.execute(
        "SELECT p.net_pnl pnl, p.capital_at_risk cap, p.entry_price ep "
        "FROM positions p JOIN market_kind k ON k.condition_id=p.condition_id "
        "WHERE p.resolved=1 AND p.first_ts>=? AND p.first_ts<? "
        f"  AND p.capital_at_risk>=50 AND p.wallet IN ({q}) AND k.kind='moneyline' "
        "  AND p.entry_price IS NOT NULL",
        [lo, hi] + list(ws)).fetchall()


def ret(rows):
    c = sum(r["cap"] for r in rows)
    return (sum(r["pnl"] for r in rows) / c) if c > 0 else None


def best_band(rows):
    """Highest capital-weighted return among bands with enough coverage. Ties
    go to the wider band."""
    if not rows:
        return FIXED
    widest = len([r for r in rows if min(LOS) <= r["ep"] <= max(HIS)])
    best = None
    for lo in LOS:
        for hi in HIS:
            if hi <= lo:
                continue
            sel = [r for r in rows if lo <= r["ep"] <= hi]
            if not widest or len(sel) < MIN_COVERAGE * widest:
                continue
            r = ret(sel)
            if r is None:
                continue
            cand = (r, hi - lo, lo, hi)
            if best is None or cand[:2] > best[:2]:
                best = cand
    return (best[2], best[3]) if best else FIXED


def summarise(rows_by_fold):
    allr = [r for rows in rows_by_fold for r in rows]
    if not allr:
        return None
    fr = [ret(rows) for rows in rows_by_fold if ret(rows) is not None]
    cap = sum(r["cap"] for r in allr)
    lo_, hi_ = sr.boot(allr)
    return (sum(r["pnl"] for r in allr) / cap, lo_, hi_,
            sum(1 for x in fr if x > 0), len(fr), min(fr), len(allr))


def main():
    con = db.connect()
    wins = wf.windows()
    banned = {r["wallet"] for r in con.execute(
        "SELECT wallet FROM wallet_metrics WHERE is_market_maker=1")}
    banned |= {r["wallet"] for r in con.execute(
        "SELECT wallet FROM wallet_metrics WHERE api_completeness IS NOT NULL "
        "AND api_completeness < ?", (config.API_COMPLETENESS_FLOOR,))}

    policy = {"fixed (live)": [], "train_best": [], "prior_best": []}
    prior_ledger = []
    slice_folds = {s: [] for s in SLICES}
    print("bands chosen per fold (each decided before that fold is scored):\n")
    for i in range(len(wins) - 1):
        tr, te = wins[i], wins[i + 1]
        ws = sr.pick_ranked(sr.wallet_stats(con, tr[0], tr[1]), banned,
                            sr.METRICS["net_pnl (live)"])
        test = rows_for(con, ws, te[0], te[1])
        train = rows_for(con, ws, tr[0], tr[1])
        b_train = best_band(train)
        b_prior = best_band(prior_ledger) if prior_ledger else FIXED
        print(f"  fold {i + 1}: train_best {b_train[0]:.2f}-{b_train[1]:.2f}   "
              f"prior_best {b_prior[0]:.2f}-{b_prior[1]:.2f}")
        policy["fixed (live)"].append([r for r in test if FIXED[0] <= r["ep"] <= FIXED[1]])
        policy["train_best"].append([r for r in test if b_train[0] <= r["ep"] <= b_train[1]])
        policy["prior_best"].append([r for r in test if b_prior[0] <= r["ep"] <= b_prior[1]])
        for s in SLICES:
            slice_folds[s].append([r for r in test if s[0] <= r["ep"] < s[1]])
        prior_ledger.extend(test)

    print(f"\n{'policy':<14}{'return':>9}{'95% CI':>21}{'folds+':>8}{'worst':>9}{'positions':>11}")
    print("-" * 72)
    for name, rbf in policy.items():
        out = summarise(rbf)
        if not out:
            continue
        r, lo_, hi_, pos, nf, worst, n = out
        ci = f"[{100*lo_:+.1f}%, {100*hi_:+.1f}%]"
        print(f"{name:<14}{100*r:>8.2f}%{ci:>21}{f'{pos}/{nf}':>8}{100*worst:>8.2f}%{n:>11,}")

    print("\neach five-cent price slice ON ITS OWN, copied positions by fold:")
    hdr = "".join(f"{'fold ' + str(k + 1):>12}" for k in range(len(wins) - 1))
    print(f"  {'slice':<12}{'pooled':>9}{'n':>7}{hdr}")
    for s in SLICES:
        folds = slice_folds[s]
        allr = [r for rows in folds for r in rows]
        if not allr:
            continue
        cells = ""
        for rows in folds:
            rr = ret(rows)
            cells += f"{(f'{100*rr:+.1f}% ({len(rows)})' if rr is not None else '-'):>12}"
        pooled = ret(allr)
        print(f"  {s[0]:.2f}-{s[1]:.2f}  {100*pooled:>+8.1f}%{len(allr):>7,}{cells}")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
