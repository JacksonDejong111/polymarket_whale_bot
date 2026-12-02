"""Would excluding losing competitions have helped -- decided WITHOUT hindsight?

sweep_category.py showed the selected wallets' copied NHL positions losing money
in every fold they appeared in (-6.64%, 0/4 folds, 7.4% of capital). The tempting
move is to drop NHL. But that table already contains every fold's result, so
choosing an exclusion from it and scoring on the same folds is selection on the
outcome -- it will look good by construction.

This asks the question a live operator could actually have answered. Exclusions
are decided per fold using only information that existed before that fold:

  none         the live rule, no competition exclusions
  train_window exclude a competition if the SELECTED wallets lost money on it in
               the ranking window -- their own recent history, strictly before
               the fold being scored
  prior_folds  exclude a competition if our COPIED positions lost money on it in
               all earlier test folds combined -- what a running paper ledger
               would have shown. The first fold has no history and excludes
               nothing.

A competition is only excluded when it carries at least MIN_SHARE of the
reference capital and MIN_N positions, so a handful of trades cannot switch a
whole league off.
"""

import sys

import config
from pmlib import db
import walk_forward as wf
import sweep_ranking as sr

MIN_SHARE = 0.01
MIN_N = 15


def prefix(slug):
    return (slug or "?").split("-")[0]


def comp_rows(con, ws, lo, hi):
    if not ws:
        return []
    q = ",".join("?" * len(ws))
    return con.execute(
        "SELECT p.net_pnl pnl, p.capital_at_risk cap, m.slug s "
        "FROM positions p JOIN markets m ON m.condition_id=p.condition_id "
        "JOIN market_kind k ON k.condition_id=p.condition_id "
        "WHERE p.resolved=1 AND p.first_ts>=? AND p.first_ts<? "
        "  AND p.capital_at_risk>=50 AND p.entry_price BETWEEN 0.30 AND 0.90 "
        f"  AND p.wallet IN ({q}) AND k.kind='moneyline'",
        [lo, hi] + list(ws)).fetchall()


def by_comp(rows):
    d = {}
    for r in rows:
        e = d.setdefault(prefix(r["s"]), [0.0, 0.0, 0])
        e[0] += r["pnl"]
        e[1] += r["cap"]
        e[2] += 1
    return d


def losers(table):
    total = sum(v[1] for v in table.values())
    if total <= 0:
        return set()
    return {k for k, (p, c, n) in table.items()
            if p < 0 and c / total >= MIN_SHARE and n >= MIN_N}


def summarise(rows_by_fold):
    allr = [r for rows in rows_by_fold for r in rows]
    if not allr:
        return None
    fr = []
    for rows in rows_by_fold:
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

    policy_rows = {"none (live)": [], "train_window": [], "prior_folds": []}
    prior_oos = {}
    nhl_log = []
    print("per-fold exclusions (decided before the fold is scored):\n")
    for i in range(len(wins) - 1):
        tr, te = wins[i], wins[i + 1]
        ws = sr.pick_ranked(sr.wallet_stats(con, tr[0], tr[1]), banned,
                            sr.METRICS["net_pnl (live)"])
        test = comp_rows(con, ws, te[0], te[1])
        train_table = by_comp(comp_rows(con, ws, tr[0], tr[1]))
        ex_train = losers(train_table)
        ex_prior = losers(prior_oos)

        policy_rows["none (live)"].append(test)
        policy_rows["train_window"].append([r for r in test if prefix(r["s"]) not in ex_train])
        policy_rows["prior_folds"].append([r for r in test if prefix(r["s"]) not in ex_prior])

        test_table = by_comp(test)
        tn = train_table.get("nhl")
        sn = test_table.get("nhl")
        nhl_log.append((i + 1,
                        (tn[0] / tn[1]) if tn and tn[1] else None, tn[2] if tn else 0,
                        (sn[0] / sn[1]) if sn and sn[1] else None, sn[2] if sn else 0))

        print(f"  fold {i + 1}: train_window excludes {sorted(ex_train) or '-'}")
        print(f"          prior_folds  excludes {sorted(ex_prior) or '-'}")

        for k, (p, c, n) in test_table.items():
            e = prior_oos.setdefault(k, [0.0, 0.0, 0])
            e[0] += p
            e[1] += c
            e[2] += n

    print(f"\n{'policy':<14}{'return':>9}{'95% CI':>21}{'folds+':>8}{'worst':>9}"
          f"{'positions':>11}{'capital':>14}")
    print("-" * 86)
    base_cap = None
    for name, rows_by_fold in policy_rows.items():
        out = summarise(rows_by_fold)
        if not out:
            continue
        ret, lo_, hi_, pos, nf, worst, n, cap = out
        if base_cap is None:
            base_cap = cap
        ci = f"[{100*lo_:+.1f}%, {100*hi_:+.1f}%]"
        print(f"{name:<14}{100*ret:>8.2f}%{ci:>21}{f'{pos}/{nf}':>8}{100*worst:>8.2f}%"
              f"{n:>11,}{cap:>14,.0f}  ({100*cap/base_cap:.0f}% of capital)")

    print("\nNHL specifically -- would its own recent history have warned us?")
    print(f"  {'fold':<6}{'selected wallets, ranking window':>36}{'copied, test fold':>24}")
    for fold, tr_ret, tr_n, te_ret, te_n in nhl_log:
        a = f"{100*tr_ret:+.2f}% on {tr_n}" if tr_ret is not None else "no NHL"
        b = f"{100*te_ret:+.2f}% on {te_n}" if te_ret is not None else "no NHL"
        print(f"  {fold:<6}{a:>36}{b:>24}")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
