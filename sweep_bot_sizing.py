"""How to size each copied bet, priced in dollars at the bot's own settings.

The bot stakes 3% of their stake on each fill, capped at $500. That mirrors their
dollar conviction but not their scale: $10,000 is a routine bet for one wallet and
an unusual one for another, and the cap only ever binds above about $16,700 of
their money, so it equalises the top of the book and nothing below it.

Two questions, two tables, both on the recommended configuration -- ten wallets
ranked on 180 days of settled outcomes, both skip rules -- across six re-ranking
schedules.

SHAPE, at matched risk. Every rule is rescaled to stake the same total dollars as
the live rule, because otherwise a sizing comparison is really a comparison of how
much money is at work. Uncapped, so the shape is what is being judged:

  their stake (live)              3% of what they put on
  their stake / their median      a big bet FOR THEM counts like a whale's big bet
  their stake / their window total  equalises wallets by how much they push through
  sqrt of their stake             dampens their conviction
  flat                            the same dollars on every bet

CAP, in real dollars. The live shape at $250, $500, $1,000, $2,000 and uncapped,
not rescaled: the point of a higher cap is that more money works.

Slippage is charged at the share shortfall the live ledger has measured, flat
across every bet size. That is this table's weak point: a bigger stake eats
further into the book, and 19 of the ledger's first 122 quoted fills were already
larger than the top of book. The high-cap rows are therefore optimistic by an
unknown amount, which is what the breakeven column is for -- it says how bad
slippage would have to get before the bigger cap gives its gain back.
"""

import statistics
import sys

import sweep_common as sc
from sweep_final import OFFSETS, comp, losing_comps
from sweep_streak_robust import history, streak

N = 10
LOOKBACK = 180
SCALE = 0.03
MAX_TRADE = 500.0
SLIPPAGE = 0.047
CAPS = [250.0, 500.0, 1000.0, 2000.0, None]

SHAPES = [
    ("their stake (live)", lambda r: r["cap"]),
    ("their stake / their median", lambda r: r["cap"] / r["med"]),
    ("their stake / their window total", lambda r: r["cap"] / r["tot"]),
    ("sqrt of their stake", lambda r: r["cap"] ** 0.5),
    ("flat, same on every bet", lambda r: 1.0),
]


def net_of(stake, ret):
    return stake * ((1 + ret) / (1 + SLIPPAGE) - 1)


def collect(con, bad, wins):
    """Per phase, the copied rows with each wallet's causal normalisers attached."""
    start = wins[1][0]
    step = wins[1][0] - wins[0][0]
    nf = len(wins) - 1
    phases = []
    for off in OFFSETS:
        folds = [[] for _ in range(nf)]
        cuts = sc.schedule(wins, 61, off)
        for t, t1 in zip(cuts, cuts[1:]):
            ws = sc.ranked(con, t - LOOKBACK * sc.DAY, t, bad, known_by=t)[:N]
            train = sc.copy_rows(con, ws, t - LOOKBACK * sc.DAY, t)
            test = sc.copy_rows(con, ws, t, t1)
            skip = {(r["w"], r["tok"]) for r in streak(test, history(train + test), 2)[1]}
            losers = losing_comps(train, t)
            by = {}
            for r in train:
                by.setdefault(r["w"], []).append(r["cap"])
            med = {w: statistics.median(v) for w, v in by.items()}
            tot = {w: sum(v) for w, v in by.items()}
            # A wallet can rank on P&L made outside what we copy and have no
            # copyable history to normalise by. The panel's own median stands in.
            fb_med = statistics.median(med.values()) if med else 1.0
            fb_tot = statistics.median(tot.values()) if tot else 1.0
            for r in test:
                if (r["w"], r["tok"]) in skip or comp(r) in losers:
                    continue
                r["med"] = med.get(r["w"]) or fb_med
                r["tot"] = tot.get(r["w"]) or fb_tot
                r["ret"] = r["pnl"] / r["cap"]
                folds[int((r["ts"] - start) // step)].append(r)
        phases.append(folds)
    return phases


def summarise(folds, stake_of):
    """Dollars per fold under one sizing rule."""
    staked = gross = net = 0.0
    biggest = 0.0
    worst = None
    top = {}
    for rows in folds:
        f_net = 0.0
        for r in rows:
            s = stake_of(r)
            staked += s
            gross += s * r["ret"]
            f_net += net_of(s, r["ret"])
            biggest = max(biggest, s)
            top[r["w"]] = top.get(r["w"], 0.0) + s
        net += f_net
        worst = f_net if worst is None else min(worst, f_net)
    n = len(folds)
    return {"staked": staked / n, "gross": gross / n, "net": net / n, "worst": worst,
            "biggest": biggest, "ret": gross / staked if staked else 0.0,
            "top_share": max(top.values()) / staked if staked and top else 0.0}


def mean(vals):
    return sum(vals) / len(vals)


def main():
    con = sc.connect()
    bad = sc.banned(con)
    wins = sc.windows()
    phases = collect(con, bad, wins)

    print(f"ten wallets, 180-day lookback, settled outcomes only, both skip rules; "
          f"{len(OFFSETS)} schedule phases")
    print(f"bot sizing {100 * SCALE:.0f}% of their stake, slippage {100 * SLIPPAGE:.1f}%; "
          f"dollars per 61-day fold\n")

    print("SHAPE, uncapped and rescaled to stake the same dollars as the live rule")
    head = (f"{'':<36}{'staked':>10}{'gross':>10}{'net':>10}{'per $':>9}"
            f"{'worst fold':>12}{'largest bet':>13}{'top wallet':>12}")
    print(head)
    print("-" * len(head))
    for name, shape in SHAPES:
        per = []
        for folds in phases:
            live_total = sum(SCALE * r["cap"] for rows in folds for r in rows)
            raw_total = sum(shape(r) for rows in folds for r in rows)
            k = live_total / raw_total if raw_total else 0.0
            per.append(summarise(folds, lambda r, s=shape, k=k: k * s(r)))
        print(f"{name:<36}{mean([p['staked'] for p in per]):>10,.0f}"
              f"{mean([p['gross'] for p in per]):>+10,.0f}{mean([p['net'] for p in per]):>+10,.0f}"
              f"{100 * mean([p['ret'] for p in per]):>8.2f}%"
              f"{min(p['worst'] for p in per):>+12,.0f}"
              f"{max(p['biggest'] for p in per):>13,.0f}"
              f"{100 * mean([p['top_share'] for p in per]):>11.0f}%")

    print("\nCAP on the live shape, in the dollars it would actually stake")
    head = (f"{'':<36}{'staked':>10}{'gross':>10}{'net':>10}{'per $':>9}"
            f"{'worst fold':>12}{'capped':>9}{'breakeven slippage':>20}")
    print(head)
    print("-" * len(head))
    rows_out = []
    for cap in CAPS:
        per, capped, total = [], 0, 0
        for folds in phases:
            stake_of = (lambda r, c=cap: min(SCALE * r["cap"], c)) if cap else \
                       (lambda r: SCALE * r["cap"])
            per.append(summarise(folds, stake_of))
            for rows in folds:
                for r in rows:
                    total += 1
                    capped += bool(cap and SCALE * r["cap"] > cap)
        rows_out.append({
            "cap": cap, "staked": mean([p["staked"] for p in per]),
            "gross": mean([p["gross"] for p in per]), "net": mean([p["net"] for p in per]),
            "ret": mean([p["ret"] for p in per]), "worst": min(p["worst"] for p in per),
            "capped": capped / total if total else 0.0})
    # Every breakeven is measured against the cap the bot actually runs, so the
    # column reads "how bad would slippage have to get before this beats today".
    base = next(r["net"] for r in rows_out if r["cap"] == MAX_TRADE)
    for r in rows_out:
        be = (r["staked"] + r["gross"]) / (base + r["staked"]) - 1
        name = (f"cap ${r['cap']:,.0f}" + ("  (live)" if r["cap"] == MAX_TRADE else "")
                if r["cap"] else "no cap")
        print(f"{name:<36}{r['staked']:>10,.0f}{r['gross']:>+10,.0f}{r['net']:>+10,.0f}"
              f"{100 * r['ret']:>8.2f}%{r['worst']:>+12,.0f}{100 * r['capped']:>8.1f}%"
              f"{100 * be:>19.1f}%")
    print("\nbreakeven slippage: what the share shortfall would have to be for that row to net")
    print(f"what the ${MAX_TRADE:,.0f} cap nets at {100 * SLIPPAGE:.1f}%. Below the measured figure")
    print("means the bigger cap is already the worse bet.")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
