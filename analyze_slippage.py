"""What following these wallets actually costs, and why no filter fixes it.

RUN 2026-09-11, on the first day of live order-book capture (n=11 quoted entries
with a recorded stake). Small sample -- the conclusions below are directional and
the live capture is what will firm them up.

HEADLINE

  gross return, 90d, live config     +17.28%  per dollar deployed
  capital-weighted slippage           ~5%
  net of slippage                    ~+12.7%

Slippage costs about 4.6 percentage points. It is a haircut, not a wipeout, and
nothing tested here recovers it.

WHAT DRIVES IT -- NOT LATENCY

  slippage vs observation lag    rho = -0.13
  slippage vs book spread        rho = +0.81

The longest-lag fill observed (548s) slipped +1.5%; the shortest (19s) slipped
+36.8%. Acting sooner does not help, which kills the obvious fixes: a shorter
poll interval, threaded polling, and reading OrderFilled events on-chain would
all have bought nothing on this problem. (On-chain still has an INDEPENDENT
justification -- it exposes the maker-side entries the data API omits -- but
that is a coverage problem, not a latency one.)

Slippage tracks the spread instead, and the spread is wide because these are
thin markets: median 0.060 at copy time, p75 0.100.

  spread <=0.02    n=5   median slippage   +1.49%
  spread 0.02-0.08 n=5   median            +6.10%
  spread >0.08     n=4   median           +30.56%

TRADE-WEIGHTED VS CAPITAL-WEIGHTED -- THE NUMBER THAT MISLEADS

  trade-weighted median   +3.70%
  capital-weighted        +5.17%   <- the one that touches P&L
  (a naive median over all quoted fills reads +14.23%)

The alarming entries are all tiny. Slippage by our stake:

  under $5   n=5  median +18.90%   $16.59 of capital
  $5 - $20   n=2  median  +7.75%   $23.57
  over $20   n=4  median  +3.70%   $117.50

Three quarters of the capital sits in one wallet's larger positions slipping
+3.92%. The +36.8% and +54.0% entries were $2.47 and $2.10 stakes -- they look
catastrophic and cost essentially nothing.

WHY NO FILTER HELPS

Illiquid markets are the MOST profitable, not the least:

  volume < $5k        n=102   return +35.46%
  $5k - $20k          n=127          +26.60%
  $20k - $100k        n=404          +19.87%
  $100k - $500k       n=760          +13.68%
  > $500k             n=767          +19.16%

There is an illiquidity premium: the edge lives partly in the books that are
hardest to trade. A volume floor at any threshold moves the backtested return by
under 1pp, because sub-$5k markets hold 0.6% of capital.

A stake floor fails the same way -- the badly-slipping trades carry no money:

  MIN_THEIR_STAKE $ 50   61% of positions   net +12.70%
  MIN_THEIR_STAKE $200   45%                net +12.95%
  MIN_THEIR_STAKE $800   25%                net +13.30%

$50 -> $800 gains 0.6pp while discarding 60% of the trades. Not worth it.

CONCLUSION: change nothing. Keep measuring. The only band that is genuinely
unprofitable after costs is their $50-$100 stakes (net -1.33%), and it is 0.4%
of capital, so even removing it is noise.
"""

import sys

import config
from pmlib import db

# Measured live, binned by OUR stake. Crude -- 11 observations in 3 buckets.
SLIP_BY_OUR_STAKE = {5.0: 0.189, 20.0: 0.0775, float("inf"): 0.037}


def slip_for(their_stake, scale=0.03):
    ours = their_stake * scale
    for k in sorted(SLIP_BY_OUR_STAKE):
        if ours < k:
            return SLIP_BY_OUR_STAKE[k]
    return SLIP_BY_OUR_STAKE[float("inf")]


def copied(con, days=90):
    ws = [w.strip().strip('",') for w in
          (config.ROOT / "papertrader" / "wallets.json").read_text().split("\n") if "0x" in w]
    q = ",".join("?" * len(ws))
    lo = config.WINDOW_END_TS - days * 86400
    return con.execute(
        f"""SELECT p.capital_at_risk cap, p.net_pnl pnl, m.volume vol
            FROM positions p LEFT JOIN markets m ON m.condition_id=p.condition_id
            WHERE p.wallet IN ({q}) AND p.resolved=1 AND p.first_ts>=?
              AND p.capital_at_risk>0
              AND p.entry_price BETWEEN ? AND ?""",
        ws + [lo, 0.30, 0.90]).fetchall()


def net_return(rows):
    """Return per dollar after applying the measured slippage to each position.

    Slippage buys fewer shares for the same dollars, so the payout scales by
    1/(1+slip) while the cost does not move. Losers are unaffected -- worthless
    shares are worthless at any count -- which is why this is milder than a flat
    haircut on P&L.
    """
    cap = sum(r["cap"] for r in rows)
    if not cap:
        return None
    net = sum((r["cap"] + r["pnl"]) / (1 + slip_for(r["cap"])) - r["cap"] for r in rows)
    return net / cap


def main():
    days = int(sys.argv[1]) if len(sys.argv) > 1 else 90
    con = db.connect()
    rows = copied(con, days)
    cap = sum(r["cap"] for r in rows)
    pnl = sum(r["pnl"] for r in rows)
    print(f"{len(rows):,} copied-band positions over {days}d, ${cap:,.0f} deployed")
    print(f"gross {100 * pnl / cap:+.2f}%   net of measured slippage "
          f"{100 * net_return(rows):+.2f}%\n")

    print("by market volume (illiquid markets earn MORE):")
    print(f"{'bucket':<18}{'n':>7}{'capital':>13}{'gross':>9}{'net':>9}")
    for a, b, lab in ((0, 5e3, "< $5k"), (5e3, 2e4, "$5k-$20k"), (2e4, 1e5, "$20k-$100k"),
                      (1e5, 5e5, "$100k-$500k"), (5e5, 1e18, "> $500k")):
        g = [r for r in rows if r["vol"] is not None and a <= r["vol"] < b]
        if not g:
            continue
        c = sum(r["cap"] for r in g)
        print(f"{lab:<18}{len(g):>7,}{c:>13,.0f}"
              f"{100 * sum(r['pnl'] for r in g) / c:>8.2f}%{100 * net_return(g):>8.2f}%")

    print("\nstake floor sweep (more filtering, barely more money):")
    for floor in (50, 100, 200, 400, 800):
        g = [r for r in rows if r["cap"] >= floor]
        if not g:
            continue
        c = sum(r["cap"] for r in g)
        print(f"  ${floor:>4}: {len(g):>5,} positions ({100 * len(g) / len(rows):>3.0f}%)  "
              f"gross {100 * sum(r['pnl'] for r in g) / c:>+6.2f}%  net {100 * net_return(g):>+6.2f}%")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
