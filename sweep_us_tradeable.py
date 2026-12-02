"""Does the strategy survive being restricted to markets a US resident can trade?

The +9.01% walk-forward was measured on every market these wallets touched. It
turns out 57% of the copied capital sits in ESPORTS -- League of Legends, Dota,
CS -- and one tracked wallet trades nothing else. Polymarket's US venue does not
list those, nor most prop markets (over/under, spreads, both-teams-to-score), so
a large share of the validated strategy was never executable by this user.

Restricting only the SCORING would flatter the result: the ranking would keep
selecting a wallet for esports profits that cannot be acted on, then get credit
for whatever else it happened to do. So both sides are restricted here -- wallets
are ranked on their tradeable P&L alone and scored on tradeable positions alone.

    python sweep_us_tradeable.py                 moneyline only (the real constraint)
    python sweep_us_tradeable.py --with-props    everything, for comparison
    python sweep_us_tradeable.py --no-dota       moneyline, and drop Dota too
"""

import random
import sys

import config
from pmlib import db
import walk_forward as wf

KINDS = {"moneyline", "prop"} if "--with-props" in sys.argv else {"moneyline"}
# Dota is 56% of the copied capital at the lowest return of any large bucket, and
# it is one wallet that trades nothing else. Excluding it is a CHOICE, unlike the
# prop restriction which the venue imposes, so it is a separate switch.
NO_DOTA = "--no-dota" in sys.argv
# The actual live setting: props are copied on major competitions, skipped on
# niche ones. This is the only comparison that answers a real decision -- the
# venue already forces the niche half, so the open question is the major half.
LIVE_CONFIG = "--live-config" in sys.argv
MAJOR = ("mlb","nba","nfl","nhl","mls","cfb","cbb","nwsl","usl1","uslc","ucl","uel",
         "epl","lal","bun","sea","fl1","fifwc","atp","wta","golf","ufc","lol","cs2",
         "dota2","lec","lck","lpl")


def _live_clause():
    """moneyline anywhere, OR a prop on a competition the venue supports."""
    likes = " OR ".join(f"m.slug LIKE '{g}-%'" for g in MAJOR)
    return f"AND (k.kind='moneyline' OR ({likes}))"
LIVE = {"lo": 0.30, "hi": 0.90, "min_size": 50.0}
NS = [3, 5, 8, 10, 12, 15, 20]
BOOT = 2000


def _kindq():
    return "(" + ",".join("?" * len(KINDS)) + ")"


def rank_tradeable(con, lo, hi, n):
    """Rank on P&L earned in TRADEABLE markets only."""
    rows = con.execute(
        f"""SELECT p.wallet, SUM(p.net_pnl) pnl, COUNT(*) c
            FROM positions p JOIN market_kind k ON k.condition_id=p.condition_id
                 JOIN markets m ON m.condition_id=p.condition_id
            WHERE p.resolved=1 AND p.first_ts>=? AND p.first_ts<?
              AND p.capital_at_risk IS NOT NULL AND p.capital_at_risk>0
              {_live_clause() if LIVE_CONFIG else f"AND k.kind IN {_kindq()}"}
              {"AND m.slug NOT LIKE 'dota2%'" if NO_DOTA else ""}
            GROUP BY p.wallet HAVING c >= ?""",
        [lo, hi] + ([] if LIVE_CONFIG else sorted(KINDS))
        + [config.MIN_RESOLVED_POSITIONS]).fetchall()
    mm = {r["wallet"] for r in con.execute(
        "SELECT DISTINCT wallet FROM wallet_metrics WHERE is_market_maker=1")}
    bad = {r["wallet"] for r in con.execute(
        "SELECT DISTINCT wallet FROM wallet_metrics WHERE api_completeness IS NOT NULL "
        "AND api_completeness < ?", (config.API_COMPLETENESS_FLOOR,))}
    rows = [r for r in rows if r["wallet"] not in mm and r["wallet"] not in bad]
    rows.sort(key=lambda r: r["pnl"], reverse=True)
    return [r["wallet"] for r in rows[:n]]


def fold_positions(con, wallets, lo, hi, tradeable_only=True):
    if not wallets:
        return []
    q = ",".join("?" * len(wallets))
    join = ("JOIN market_kind k ON k.condition_id=p.condition_id "
            "JOIN markets m ON m.condition_id=p.condition_id") if tradeable_only else ""
    cond = ((_live_clause() if LIVE_CONFIG else f"AND k.kind IN {_kindq()}")
            + (" AND m.slug NOT LIKE 'dota2%'" if NO_DOTA else "")) if tradeable_only else ""
    args = [lo, hi, LIVE["min_size"], LIVE["lo"], LIVE["hi"]] + list(wallets)
    if tradeable_only and not LIVE_CONFIG:
        args += sorted(KINDS)
    return con.execute(
        f"""SELECT p.net_pnl, p.capital_at_risk cap FROM positions p {join}
            WHERE p.resolved=1 AND p.first_ts>=? AND p.first_ts<? AND p.capital_at_risk>=?
              AND p.entry_price>=? AND p.entry_price<? AND p.wallet IN ({q}) {cond}""",
        args).fetchall()


def boot_ci(rows, seed=7):
    if not rows:
        return None, None
    rnd = random.Random(seed)
    pairs = [(r["net_pnl"], r["cap"]) for r in rows]
    out = []
    for _ in range(BOOT):
        s = [pairs[rnd.randrange(len(pairs))] for _ in range(len(pairs))]
        c = sum(x[1] for x in s)
        if c > 0:
            out.append(sum(x[0] for x in s) / c)
    out.sort()
    return out[int(0.025 * len(out))], out[int(0.975 * len(out))]


def main():
    con = db.init()
    wins = wf.windows()
    print("TRADEABLE UNIVERSE = " + ("LIVE CONFIG (moneyline + major-league props)"
          if LIVE_CONFIG else str(sorted(KINDS)))
          + ("  (Dota excluded)" if NO_DOTA else ""))
    print(f"walk-forward, {len(wins) - 1} folds, band {LIVE['lo']}-{LIVE['hi']}, "
          f"their stake >= ${LIVE['min_size']:.0f}\n")
    print(f"{'N':>3}{'pooled ret':>12}{'95% CI':>20}{'folds +':>9}{'positions':>11}"
          f"{'capital':>13}{'worst fold':>12}")
    print("-" * 80)
    for n in NS:
        allr, fr = [], []
        for i in range(len(wins) - 1):
            tr, te = wins[i], wins[i + 1]
            ws = rank_tradeable(con, tr[0], tr[1], n)
            rows = fold_positions(con, ws, te[0], te[1])
            if not rows:
                continue
            allr += rows
            c = sum(r["cap"] for r in rows)
            if c > 0:
                fr.append(sum(r["net_pnl"] for r in rows) / c)
        if not allr:
            continue
        cap = sum(r["cap"] for r in allr)
        ret = sum(r["net_pnl"] for r in allr) / cap
        lo_, hi_ = boot_ci(allr)
        print(f"{n:>3}{100 * ret:>11.2f}%{f'[{100*lo_:+.2f}%, {100*hi_:+.2f}%]':>20}"
              f"{f'{sum(1 for x in fr if x>0)}/{len(fr)}':>9}{len(allr):>11,}"
              f"{cap:>13,.0f}{100 * min(fr):>11.2f}%")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
