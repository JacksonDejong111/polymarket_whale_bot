"""What bankroll and what limits actually maximise return, over the last 90 days.

"Maximise profit" has a trivial answer without a constraint -- copy everything at
infinite size. The question worth asking is return on a FIXED bankroll: raise the
mirroring scale until exposure starts hitting the ceiling, at which point trades
get rejected and the extra size starts costing more than it earns.

The simulation replays every copied-band position chronologically:

  stake      = min(their capital at risk * SCALE, PER_TRADE_CAP)
  our P&L    = stake * their realised return per dollar
  a position is REJECTED if opening it would breach the exposure cap or the
  concurrent-position cap -- and a rejected trade earns nothing, which is how
  the cost of being too levered shows up

Rejection is first-come-first-served, exactly as the live bot would behave: it
cannot know whether a better trade is coming in ten minutes.
"""

import sys
from collections import defaultdict

import config
from pmlib import db, stats

WALLETS_FILE = config.ROOT / "papertrader" / "wallets.json"
PER_TRADE_CAP = 250.0


def load(days=90):
    con = db.connect()
    ws = [w.strip().strip('",') for w in WALLETS_FILE.read_text().split("\n") if "0x" in w]
    q = ",".join("?" * len(ws))
    lo = config.WINDOW_END_TS - days * 86400
    rows = con.execute(
        f"""SELECT p.first_ts, p.resolution_ts, p.capital_at_risk cap,
                   p.return_per_dollar rpd
            FROM positions p
            WHERE p.wallet IN ({q}) AND p.resolved=1 AND p.first_ts>=?
              AND p.capital_at_risk>0 AND p.resolution_ts IS NOT NULL
              AND p.return_per_dollar IS NOT NULL
              AND p.entry_price BETWEEN ? AND ?
            ORDER BY p.first_ts""",
        ws + [lo, 0.30, 0.90]).fetchall()
    con.close()
    return [(r["first_ts"], r["resolution_ts"], r["cap"], r["rpd"]) for r in rows]


def simulate(rows, scale, max_exposure, max_open, per_trade_cap=PER_TRADE_CAP):
    """Returns (pnl, taken, rejected, peak_exposure, peak_open, deployed)."""
    # Event queue of (resolution_ts, stake) for positions currently open.
    import heapq
    live = []
    exposure = 0.0
    pnl = 0.0
    taken = rejected = 0
    peak_exp = 0.0
    peak_open = 0
    deployed = 0.0

    for ts, res_ts, cap, rpd in rows:
        # Release anything that resolved before this moment.
        while live and live[0][0] <= ts:
            _, st = heapq.heappop(live)
            exposure -= st

        stake = min(cap * scale, per_trade_cap)
        if stake <= 0:
            continue
        if exposure + stake > max_exposure or len(live) + 1 > max_open:
            rejected += 1
            continue

        exposure += stake
        deployed += stake
        pnl += stake * rpd
        heapq.heappush(live, (res_ts, stake))
        taken += 1
        peak_exp = max(peak_exp, exposure)
        peak_open = max(peak_open, len(live))

    return pnl, taken, rejected, peak_exp, peak_open, deployed


def sweep(rows, bankrolls, scales, label=""):
    out = []
    for bank in bankrolls:
        best = None
        for sc in scales:
            pnl, tk, rj, pe, po, dep = simulate(rows, sc, bank, 10_000)
            ret = pnl / bank
            rec = {"bankroll": bank, "scale": sc, "pnl": pnl, "return": ret,
                   "taken": tk, "rejected": rj, "peak_exposure": pe,
                   "peak_open": po, "deployed": dep,
                   "utilisation": pe / bank}
            out.append(rec)
            if best is None or ret > best["return"]:
                best = rec
        print(f"{label}bankroll ${bank:>8,.0f}  best scale {best['scale']:>6.2%}  "
              f"P&L ${best['pnl']:>10,.0f}  return {best['return']:>8.1%}  "
              f"peak ${best['peak_exposure']:>8,.0f} ({best['utilisation']:>5.0%})  "
              f"taken {best['taken']:>5}/{best['taken'] + best['rejected']:<5}")
    return out


def main():
    days = int(sys.argv[1]) if len(sys.argv) > 1 else 90
    rows = load(days)
    print(f"copied-band positions in the last {days} days: {len(rows):,}")
    tot_their_cap = sum(r[2] for r in rows)
    gross = sum(r[2] * r[3] for r in rows)
    print(f"their capital ${tot_their_cap:,.0f}  their P&L ${gross:,.0f}  "
          f"({100 * gross / tot_their_cap:+.2f}%)\n")

    scales = [0.002, 0.005, 0.01, 0.02, 0.03, 0.05, 0.075, 0.10, 0.15, 0.20, 0.30, 0.50]
    banks = [1_000, 2_500, 5_000, 10_000, 25_000, 50_000, 100_000]

    print("=== OPTIMAL SCALE PER BANKROLL (unlimited position count) ===")
    all_recs = sweep(rows, banks, scales)

    print("\n=== DOES A POSITION-COUNT CAP HELP OR HURT? (at $10k, best scale) ===")
    best10 = max((r for r in all_recs if r["bankroll"] == 10_000), key=lambda r: r["return"])
    sc = best10["scale"]
    print(f"{'max open':>10}{'P&L':>12}{'return':>10}{'taken':>8}{'rejected':>10}")
    for mo in (10, 25, 50, 100, 200, 500, 10_000):
        pnl, tk, rj, pe, po, dep = simulate(rows, sc, 10_000, mo)
        print(f"{mo:>10}{pnl:>12,.0f}{pnl / 10_000:>9.1%}{tk:>8}{rj:>10}")

    print("\n=== STABILITY: first 45 days vs last 45 days ===")
    mid = config.WINDOW_END_TS - 45 * 86400
    a = [r for r in rows if r[0] < mid]
    b = [r for r in rows if r[0] >= mid]
    for lab, sub in (("first half", a), ("second half", b)):
        if not sub:
            continue
        print(f"\n  {lab} ({len(sub):,} positions)")
        sweep(sub, [10_000], scales, label="    ")

    return 0


if __name__ == "__main__":
    sys.exit(main())
