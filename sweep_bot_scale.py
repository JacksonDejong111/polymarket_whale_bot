"""What the recommended rules would have made at the paper bot's own sizing.

Every return so far is weighted by the WALLETS' capital: a $300,000 position
counts 300 times a $1,000 one. The bot does not size like that. It stakes 3% of
their stake, capped at $500 a trade, so anything they bet above about $16,700 is
copied at the same $500. If the edge lives in their largest bets -- and the
sizing sweep said it does -- the cap hands part of it back.

This replays the main configurations at bot sizing, in dollars per 61 days,
before and after the slippage measured live: buying at a price (1 + s) worse than
theirs turns a return r into (1 + r) / (1 + s) - 1. The cap on total exposure per
token across wallets and any bankroll limit are not modelled.

SCALE, MAX_TRADE and SLIPPAGE mirror papertrader/config.py's PAPER_SCALE and
PAPER_MAX_PER_TRADE defaults and the capital-weighted slippage the live ledger
measured on its first 90 quoted fills.
"""

import sys

import sweep_common as sc
from sweep_activity import SCAN, active_since
from sweep_final import OFFSETS, comp, losing_comps
from sweep_streak_robust import history, streak

N = 10
SCALE = 0.03
MAX_TRADE = 500.0
SLIPPAGE = 0.043

CONFIGS = [
    ("live: 10 wallets, 61 days, no rules", 61, False, None),
    ("10 wallets, 180 days, no rules", 180, False, None),
    ("10 wallets, 120 days, both rules", 120, True, None),
    ("10 wallets, 180 days, both rules", 180, True, None),
    ("same, active in the last 30 days", 180, True, 30),
]


def bot(rows):
    stake = gross = net = 0.0
    capped = 0
    for r in rows:
        s = min(SCALE * r["cap"], MAX_TRADE)
        ret = r["pnl"] / r["cap"]
        stake += s
        gross += s * ret
        net += s * ((1 + ret) / (1 + SLIPPAGE) - 1)
        capped += SCALE * r["cap"] > MAX_TRADE
    return stake, gross, net, capped


def main():
    con = sc.connect()
    bad = sc.banned(con)
    wins = sc.windows()
    start = wins[1][0]
    step = wins[1][0] - wins[0][0]
    nf = len(wins) - 1

    print(f"bot sizing: {100 * SCALE:.0f}% of their stake, capped at ${MAX_TRADE:.0f}; slippage "
          f"{100 * SLIPPAGE:.1f}%; ranking on settled outcomes; 6 schedule phases; dollars per 61 days\n")
    w = 40
    head = (f"{'':<{w}}{'their $ return':>15}{'bot return':>12}{'staked':>10}{'gross':>10}"
            f"{'net':>10}{'worst phase':>13}{'worst fold':>12}{'capped':>8}")
    print(head)
    print("-" * len(head))
    for name, lb, rules, act in CONFIGS:
        research, bot_ret, staked, gross, net, worst_phase, worst_fold, capped, n = ([] for _ in range(9))
        for off in OFFSETS:
            folds = [[] for _ in range(nf)]
            cuts = sc.schedule(wins, 61, off)
            for t, t1 in zip(cuts, cuts[1:]):
                order = sc.ranked(con, t - lb * sc.DAY, t, bad, known_by=t)
                if act:
                    top = order[:SCAN]
                    alive = active_since(con, top, t - act * sc.DAY, t)
                    ws = [x for x in top if x in alive][:N]
                else:
                    ws = order[:N]
                test = sc.copy_rows(con, ws, t, t1)
                if rules:
                    train = sc.copy_rows(con, ws, t - lb * sc.DAY, t)
                    skip = {(r["w"], r["tok"]) for r in streak(test, history(train + test), 2)[1]}
                    losers = losing_comps(train, t)
                    test = [r for r in test if (r["w"], r["tok"]) not in skip and comp(r) not in losers]
                for r in test:
                    folds[int((r["ts"] - start) // step)].append(r)
            research.append(sc.summary(folds)["ret"])
            per = [bot(rows) for rows in folds]
            s = sum(x[0] for x in per)
            staked.append(s / nf)
            gross.append(sum(x[1] for x in per) / nf)
            net.append(sum(x[2] for x in per) / nf)
            bot_ret.append(sum(x[1] for x in per) / s)
            worst_phase.append(sum(x[2] for x in per) / nf)
            worst_fold.append(min(x[2] for x in per))
            capped.append(sum(x[3] for x in per))
            n.append(sum(len(rows) for rows in folds))
        avg = lambda v: sum(v) / len(v)
        print(f"{name:<{w}}{100 * avg(research):>14.2f}%{100 * avg(bot_ret):>11.2f}%"
              f"{avg(staked):>10,.0f}{avg(gross):>+10,.0f}{avg(net):>+10,.0f}"
              f"{min(worst_phase):>+13,.0f}{min(worst_fold):>+12,.0f}"
              f"{100 * sum(capped) / sum(n):>7.0f}%")
    print("\ngross and net are average dollars per 61-day fold; worst phase is the lowest average")
    print("net across the six schedules, worst fold the single worst 61 days in any of them.")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
