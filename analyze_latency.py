"""Would a faster bot pay less? Splitting the cost of following into drift and spread.

Every copied buy records the book at the moment of copying: the best ask we could
have hit, the mid between best bid and best ask, the spread, and how many seconds
behind their fill we were. That is enough to split what we pay into two parts with
different cures.

  DRIFT   the mid moved between their fill and ours. This is the part speed buys
          back. If it is large and grows with the delay, a faster bot pays less.
  SPREAD  we cross from the mid to the ask. This is the cost of being a taker in
          that market at all: no amount of speed touches it. Only picking thicker
          markets, or resting an order instead of crossing, does.

The floor matters as much as the median. If the fastest copies the bot ever made
are still a minute behind, that minute is the data API's own publication lag, and
no polling change can go below it -- only reading fills from the chain would.

Last block simulates the market-selection alternative: skip the copy when the book
is wider than X at the moment we would cross it, scored on the real fills.

    python analyze_latency.py --db papertrader/data/paper-live.db
"""

import argparse
import sqlite3
import sys


def pct(v):
    return f"{100 * v:+.1f}%"


def med(v):
    s = sorted(v)
    return s[len(s) // 2] if s else 0.0


def spearman(xs, ys):
    """Rank correlation: the relationship here is not linear and one outlier fill
    would dominate Pearson."""
    def ranks(v):
        order = sorted(range(len(v)), key=lambda i: v[i])
        out = [0.0] * len(v)
        for pos, i in enumerate(order):
            out[i] = pos
        return out
    rx, ry = ranks(xs), ranks(ys)
    n = len(xs)
    if n < 3:
        return 0.0
    mx, my = sum(rx) / n, sum(ry) / n
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    dx = sum((a - mx) ** 2 for a in rx) ** 0.5
    dy = sum((b - my) ** 2 for b in ry) ** 0.5
    return num / (dx * dy) if dx and dy else 0.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="papertrader/data/paper-live.db")
    a = ap.parse_args()
    con = sqlite3.connect(a.db)
    con.row_factory = sqlite3.Row

    rows = [r for r in con.execute(
        """SELECT f.*, m.slug slug FROM fills f LEFT JOIN markets m
                  ON m.condition_id = f.condition_id
           WHERE f.copied=1 AND f.side='BUY' AND f.quote_price IS NOT NULL
             AND f.quote_mid IS NOT NULL AND f.price > 0""")]
    if not rows:
        print("no quoted buys yet")
        return 1

    for r in rows:
        r = dict(r)
    data = []
    for r in rows:
        p = r["price"]
        data.append({
            "lag": r["quote_lag"] if r["quote_lag"] is not None else 0,
            "total": r["quote_price"] / p - 1.0,
            "drift": (r["quote_mid"] - p) / p,
            "spread": (r["quote_price"] - r["quote_mid"]) / p,
            "width": (r["quote_spread"] or 0.0) / p,
            "usd": r["paper_usd"] or 0.0,
            "comp": (r["slug"] or "?").split("-")[0],
            "thin": bool(r["quote_depth"] is not None and r["paper_shares"] > r["quote_depth"]),
        })

    lags = sorted(d["lag"] for d in data)
    print(f"{len(data)} copied buys with a book reading\n")
    print("HOW FAR BEHIND THEM")
    print(f"  fastest {lags[0]}s · 10th pct {lags[len(lags) // 10]}s · median "
          f"{lags[len(lags) // 2]}s · 90th pct {lags[9 * len(lags) // 10]}s · "
          f"slowest {lags[-1]}s")
    print(f"  the fastest copy is the floor: below it lies the data API's own "
          f"publication lag,\n  which no polling change can beat.\n")

    print("WHAT WE PAY, SPLIT")
    print(f"  {'':<22}{'median':>10}{'weighted by our $':>20}")
    tot_usd = sum(d["usd"] for d in data) or 1.0
    for name, key in (("total over their price", "total"), ("  drift (speed fixes)", "drift"),
                      ("  spread (speed does not)", "spread")):
        w = sum(d[key] * d["usd"] for d in data) / tot_usd
        print(f"  {name:<22}{pct(med([d[key] for d in data])):>10}{pct(w):>20}")
    print(f"  rank correlation of drift with delay: "
          f"{spearman([d['lag'] for d in data], [d['drift'] for d in data]):+.2f}")
    print(f"  rank correlation of total with book width: "
          f"{spearman([d['width'] for d in data], [d['total'] for d in data]):+.2f}\n")

    print("BY HOW LATE WE WERE")
    print(f"  {'delay':<16}{'fills':>7}{'drift':>10}{'spread':>10}{'total':>10}")
    for lo, hi, lab in ((0, 90, "under 90s"), (90, 180, "90-180s"), (180, 300, "180-300s"),
                        (300, 600, "300-600s"), (600, 10 ** 9, "over 600s")):
        g = [d for d in data if lo <= d["lag"] < hi]
        if not g:
            continue
        print(f"  {lab:<16}{len(g):>7}{pct(med([d['drift'] for d in g])):>10}"
              f"{pct(med([d['spread'] for d in g])):>10}"
              f"{pct(med([d['total'] for d in g])):>10}")
    print()

    print("BY MARKET")
    print(f"  {'competition':<16}{'fills':>7}{'drift':>10}{'spread':>10}{'total':>10}{'thin':>7}")
    by = {}
    for d in data:
        by.setdefault(d["comp"], []).append(d)
    for c, g in sorted(by.items(), key=lambda x: -len(x[1]))[:10]:
        print(f"  {c:<16}{len(g):>7}{pct(med([d['drift'] for d in g])):>10}"
              f"{pct(med([d['spread'] for d in g])):>10}"
              f"{pct(med([d['total'] for d in g])):>10}"
              f"{sum(1 for d in g if d['thin']):>7}")
    print()

    # ------------------------------------------------ the market-selection option
    first = {}
    for r in con.execute("""SELECT wallet, token_id, price, quote_price, quote_spread
                            FROM fills WHERE copied=1 AND side='BUY' ORDER BY ts"""):
        first.setdefault((r["wallet"], r["token_id"]), r)
    settled = con.execute("SELECT * FROM positions WHERE final_pnl IS NOT NULL").fetchall()
    print("SKIP THE WIDE BOOKS -- what it would have done to the settled ledger")
    print(f"  {'rule':<26}{'skipped':>9}{'kept, booked':>14}{'kept, after slippage':>22}")
    base = sum(p["final_pnl"] for p in settled)
    base_real = sum(p["real_final_pnl"] if p["real_final_pnl"] is not None else p["final_pnl"]
                    for p in settled)
    print(f"  {'copy everything (today)':<26}{0:>9}{base:>+14,.2f}{base_real:>+22,.2f}")
    for thr in (0.02, 0.04, 0.06, 0.10):
        keep = keep_real = 0.0
        n = 0
        for p in settled:
            f = first.get((p["wallet"], p["token_id"]))
            width = (f["quote_spread"] / f["price"]) if (f and f["quote_spread"] and f["price"]) else 0.0
            r = p["real_final_pnl"] if p["real_final_pnl"] is not None else p["final_pnl"]
            if width > thr:
                n += 1
                continue
            keep += p["final_pnl"]
            keep_real += r
        print(f"  {'skip books wider than ' + f'{100 * thr:.0f}%':<26}{n:>9}"
              f"{keep:>+14,.2f}{keep_real:>+22,.2f}")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
