"""Should each wallet get its own entry band, or does one band fit all?

RESULT (5-fold walk-forward, top 10 wallets, their stake >= $50). Run 2026-09-11.

  policy                pooled ret                95% CI  positions      capital
  GLOBAL 0.30-0.90           9.02%     [+2.71%, +15.18%]      3,432   20,342,760
  PER-WALLET                 8.90%     [-0.49%, +17.11%]      2,639   14,229,633
  SHRUNK                     7.43%     [-1.40%, +15.41%]      2,565   13,805,688

CONCLUSION: keep one global band. Tuning per wallet is slightly worse on the
point estimate and much worse on confidence -- the interval widens from 12.5pp
to 17.6pp and crosses zero, while the global band excludes zero.

The premise was sound. Wallets really do differ in where their edge sits, over
90 days at a $50 floor:

  wallet         0.05-0.20  0.20-0.30  0.30-0.45  0.45-0.60  0.60-0.75  0.75-0.90
  0xc72d7dcd          -          -        38.0%      46.0%      48.4%        -
  0x3968f7c9      148.0%     182.6%       95.7%      46.7%      30.5%     14.9%
  0x6db983ff      325.8%         -           -          -       16.2%     -3.9%
  0x68e1e8ef      -63.3%     -39.9%        3.2%      15.3%       8.9%     12.7%

Three different shapes: two wallets earn most in longshots the band excludes,
one LOSES there and only works inside it. So the band cannot be right for all of
them -- and tuning it per wallet still fails.

WHY IT FAILS. The optimiser picked narrow bands:

  0.30-0.90 (global)  10 of 45 wallet-folds
  0.05-0.60            4
  0.10-0.60            4
  0.40-0.60            3
  0.50-0.60            2

In 35 of 45 wallet-folds it beat the global band on the training window, and it
did not transfer. Those narrow bands discard 23% of positions and 30% of capital
in the test window without earning more per dollar. The band is not a compromise
across ten traders -- it is the widest defensible setting, and the width is what
buys the sample size that makes the result measurable at all. Optimising return
per dollar while destroying the dollars is a bad trade.

Half the wallets cannot support the fit regardless: StraddleSeller has ~18
positions per training fold, tsihkodiives ~21, hitaobicho ~33, HongYunX ~36.
Fitting two parameters on that is fitting noise, and the eye-catching longshot
returns above (379.5%, 325.8%) come from the thinnest buckets, where two 20:1
winners produce any figure you like.

This is the same failure as every other attempt to make the strategy more
specific -- see sweep_n_wallets.py for N, in-band ranking, and the visibility
gate. Narrowing what a decision is based on makes the decision noisier, and the
noise costs more than the precision gains.

The test itself:


Tuning a band per wallet means fitting 20 parameters where the live config fits
2. On any single window that MUST look better -- more freedom always fits the
past more closely. The only question worth asking is whether the bands chosen on
one window still help on the next one, so every band here is fitted strictly
inside the ranking window and then applied to the fold that follows.

Three policies are compared on identical folds and identical wallet selections,
so the only difference is the band:

  GLOBAL     the live 0.30-0.90 for everyone
  PER-WALLET the band that maximised capital-weighted return on the train window
  SHRUNK     per-wallet, but only where the wallet has >= MIN_TRAIN positions to
             fit on; everyone else keeps the global band
"""

import random
import sys

import config
from pmlib import db
import walk_forward as wf

LOS = [0.05, 0.10, 0.20, 0.25, 0.30, 0.35, 0.40, 0.50]
HIS = [0.60, 0.70, 0.75, 0.80, 0.85, 0.90, 0.95, 0.98]
GLOBAL = (0.30, 0.90)
MIN_TRAIN = 30
MIN_SIZE = 50.0
N_WALLETS = 10


def wallet_positions(con, wallet, lo, hi):
    return con.execute(
        """SELECT entry_price ep, capital_at_risk cap, net_pnl pnl FROM positions
           WHERE wallet=? AND resolved=1 AND first_ts>=? AND first_ts<?
             AND capital_at_risk>=? AND entry_price IS NOT NULL""",
        (wallet, lo, hi, MIN_SIZE)).fetchall()


def best_band(rows):
    """Band maximising capital-weighted return on the rows given. Ties go to the
    wider band -- a narrow band that wins by a hair is usually fitting noise."""
    best = None
    for a in LOS:
        for b in HIS:
            if b <= a:
                continue
            sel = [r for r in rows if a <= r["ep"] <= b]
            cap = sum(r["cap"] for r in sel)
            if len(sel) < MIN_TRAIN or cap <= 0:
                continue
            ret = sum(r["pnl"] for r in sel) / cap
            width = b - a
            if best is None or (ret, width) > (best[0], best[3] - best[2]):
                best = (ret, len(sel), a, b)
    return (best[2], best[3]) if best else GLOBAL


def score(rows, band):
    a, b = band
    sel = [r for r in rows if a <= r["ep"] <= b]
    return sel


def boot_ci(rows, seed=11, n=1500):
    if not rows:
        return None, None
    rnd = random.Random(seed)
    pairs = [(r["pnl"], r["cap"]) for r in rows]
    out = []
    for _ in range(n):
        s = [pairs[rnd.randrange(len(pairs))] for _ in range(len(pairs))]
        c = sum(x[1] for x in s)
        if c > 0:
            out.append(sum(x[0] for x in s) / c)
    out.sort()
    return out[int(0.025 * len(out))], out[int(0.975 * len(out))]


def main():
    con = db.init()
    wins = wf.windows()
    policies = {"GLOBAL 0.30-0.90": [], "PER-WALLET": [], "SHRUNK": []}
    fold_ret = {k: [] for k in policies}
    chosen = []

    for i in range(len(wins) - 1):
        tr, te = wins[i], wins[i + 1]
        ws = wf.rank_wallets(con, tr[0], tr[1], "net_pnl", N_WALLETS)
        for w in ws:
            train = wallet_positions(con, w, tr[0], tr[1])
            test = wallet_positions(con, w, te[0], te[1])
            if not test:
                continue
            band = best_band(train)
            n_train = len([r for r in train if GLOBAL[0] <= r["ep"] <= GLOBAL[1]])
            shrunk = band if n_train >= MIN_TRAIN else GLOBAL
            chosen.append((i + 1, w, band, n_train))
            policies["GLOBAL 0.30-0.90"] += score(test, GLOBAL)
            policies["PER-WALLET"] += score(test, band)
            policies["SHRUNK"] += score(test, shrunk)
        for k in policies:
            pass
        # per-fold returns
        for k in policies:
            sel = policies[k]
            fold_ret[k].append(sel)

    print(f"walk-forward, {len(wins)-1} folds, top {N_WALLETS} wallets, "
          f"their stake >= ${MIN_SIZE:.0f}\n")
    print(f"{'policy':<20}{'pooled ret':>12}{'95% CI':>22}{'positions':>11}{'capital':>13}")
    print("-" * 78)
    for k, rows in policies.items():
        if not rows:
            continue
        cap = sum(r["cap"] for r in rows)
        ret = sum(r["pnl"] for r in rows) / cap
        lo_, hi_ = boot_ci(rows)
        print(f"{k:<20}{100*ret:>11.2f}%"
              f"{f'[{100*lo_:+.2f}%, {100*hi_:+.2f}%]':>22}{len(rows):>11,}{cap:>13,.0f}")

    print(f"\nbands the optimiser picked (fold, wallet, band, train positions in band):")
    from collections import Counter
    c = Counter(b for _, _, b, _ in chosen)
    for band, n in c.most_common(10):
        flag = "  <- the global band" if band == GLOBAL else ""
        print(f"  {band[0]:.2f}-{band[1]:.2f}   chosen {n:>3} times{flag}")
    same = sum(1 for _, _, b, _ in chosen if b == GLOBAL)
    print(f"\n  {same}/{len(chosen)} wallet-folds kept the global band anyway")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
