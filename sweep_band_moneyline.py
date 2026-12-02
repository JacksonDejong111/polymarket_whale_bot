"""Is 0.30-0.90 still the right entry band now that only moneylines are copied?

The band was validated on the whole book, props included. Props were then shown
to lose out of sample and were dropped. Prop markets trade at different prices
than moneylines, so the band that was optimal with props in may not be optimal
without them. One GLOBAL band is re-swept here; per-wallet bands were already
tested and rejected (sweep_per_wallet_band.py).

Wallets are ranked once per fold; the band only changes which of their trades
are scored, so every band sees the identical selection.
"""

import sys

import config
from pmlib import db
import walk_forward as wf
import sweep_ranking as sr

LOS = [0.10, 0.20, 0.25, 0.30, 0.35, 0.40, 0.50]
HIS = [0.70, 0.80, 0.85, 0.90, 0.95, 0.98]
MIN_POSITIONS = 200


def main():
    con = db.connect()
    wins = wf.windows()
    banned = {r["wallet"] for r in con.execute(
        "SELECT wallet FROM wallet_metrics WHERE is_market_maker=1")}
    banned |= {r["wallet"] for r in con.execute(
        "SELECT wallet FROM wallet_metrics WHERE api_completeness IS NOT NULL "
        "AND api_completeness < ?", (config.API_COMPLETENESS_FLOOR,))}
    fold_rows = []
    for i in range(len(wins) - 1):
        tr, te = wins[i], wins[i + 1]
        ws = sr.pick_ranked(sr.wallet_stats(con, tr[0], tr[1]), banned,
                            sr.METRICS["net_pnl (live)"])
        if not ws:
            fold_rows.append([])
            continue
        q = ",".join("?" * len(ws))
        fold_rows.append(con.execute(
            "SELECT p.net_pnl pnl, p.capital_at_risk cap, p.entry_price ep "
            "FROM positions p JOIN market_kind k ON k.condition_id=p.condition_id "
            "WHERE p.resolved=1 AND p.first_ts>=? AND p.first_ts<? "
            f"  AND p.capital_at_risk>=50 AND p.wallet IN ({q}) AND k.kind='moneyline' "
            "  AND p.entry_price IS NOT NULL",
            [te[0], te[1]] + ws).fetchall())

    results = []
    for lo in LOS:
        for hi in HIS:
            if hi <= lo:
                continue
            allr, fr = [], []
            for rows in fold_rows:
                sel = [r for r in rows if lo <= r["ep"] <= hi]
                if not sel:
                    continue
                allr += sel
                c = sum(r["cap"] for r in sel)
                if c > 0:
                    fr.append(sum(r["pnl"] for r in sel) / c)
            if len(allr) < MIN_POSITIONS:
                continue
            cap = sum(r["cap"] for r in allr)
            results.append((lo, hi, sum(r["pnl"] for r in allr) / cap,
                            sum(1 for x in fr if x > 0), len(fr), min(fr), len(allr), allr))
    results.sort(key=lambda x: -x[2])

    print("global entry band, moneyline only, top 10 by trailing net P&L")
    print(f"(bands with fewer than {MIN_POSITIONS} positions are not shown)\n")
    print(f"{'band':<12}{'return':>9}{'95% CI':>21}{'folds+':>8}{'worst':>9}{'positions':>11}")
    print("-" * 70)
    shown = 0
    for lo, hi, ret, pos, nf, worst, n, allr in results:
        live = abs(lo - 0.30) < 1e-9 and abs(hi - 0.90) < 1e-9
        if shown >= 12 and not live:
            continue
        lo_, hi_ = sr.boot(allr)
        ci = f"[{100*lo_:+.1f}%, {100*hi_:+.1f}%]"
        tag = "  <- live" if live else ""
        print(f"{lo:.2f}-{hi:.2f}  {100*ret:>8.2f}%{ci:>21}{f'{pos}/{nf}':>8}"
              f"{100*worst:>8.2f}%{n:>11,}{tag}")
        shown += 1
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
