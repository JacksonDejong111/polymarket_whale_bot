"""What the live paper ledger says, trade by trade.

The backtest measures wallets. This measures the BOT: the same signal after a
60-second poll delay, a crossed spread, a per-trade cap and a token cap. Only the
live ledger can price those, which is the whole reason it exists.

Read every number here against its sample. At the time of writing the ledger held
about five days and under a hundred settled positions, most of them copied under
the previous wallet list and before either skip rule existed, and its P&L is
dominated by a handful of positions. Splits by league or price bucket are
descriptive, not evidence.

Two candidate rules are simulated against the real fills, both decided at entry:

  price moved   skip the copy when the book has already moved against their fill
                price by more than X. The bot records the book at the moment it
                copies, so this can be measured rather than guessed.
  both sides    skip a buy in an outcome whose opposite side is already held.
                Buying the other side is often how these wallets EXIT; mirrored
                blindly it opens a second position that has to lose.

    python analyze_live_ledger.py --db papertrader/data/paper-live.db
"""

import argparse
import datetime as dt
import json
import sqlite3
import sys

EPS = 1e-9


def day(ts):
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%m-%d %H:%M") if ts else "-"


def money(v):
    return f"{v:+,.2f}"


def table(title, rows, cols):
    print(title)
    head = "  " + "".join(f"{c[0]:>{c[1]}}" if i else f"{c[0]:<{c[1]}}"
                          for i, c in enumerate(cols))
    print(head)
    for r in rows:
        print("  " + "".join(f"{v:>{c[1]}}" if i else f"{str(v)[:c[1]]:<{c[1]}}"
                             for i, (v, c) in enumerate(zip(r, cols))))
    print()


def bucketed(positions, key, order):
    agg = {}
    for p in positions:
        b = key(p)
        d = agg.setdefault(b, [0, 0.0, 0.0, 0])
        d[0] += 1
        d[1] += p["cost_basis"] or 0.0
        d[2] += p["final_pnl"]
        d[3] += 1 if p["final_pnl"] > 0 else 0
    out = []
    for b in order:
        if b not in agg:
            continue
        n, staked, pnl, wins = agg[b]
        out.append((b, n, f"{staked:,.0f}", money(pnl),
                    f"{100 * pnl / staked:.1f}%" if staked > EPS else "-",
                    f"{wins}/{n}"))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="papertrader/data/paper-live.db")
    a = ap.parse_args()
    con = sqlite3.connect(a.db)
    con.row_factory = sqlite3.Row

    names = {r["wallet"]: r["name"] for r in con.execute("SELECT wallet, name FROM wallet_names")}
    label = lambda w: names.get(w, w[:10])
    settled = con.execute(
        """SELECT p.*, m.slug slug FROM positions p LEFT JOIN markets m
                  ON m.condition_id = p.condition_id
           WHERE p.final_pnl IS NOT NULL""").fetchall()
    open_pos = con.execute("SELECT * FROM positions WHERE final_pnl IS NULL").fetchall()
    if not settled:
        print("no settled positions yet")
        return 1

    pnl = sum(p["final_pnl"] for p in settled)
    staked = sum(p["cost_basis"] or 0.0 for p in settled)
    real = sum(p["real_final_pnl"] if p["real_final_pnl"] is not None else p["final_pnl"]
               for p in settled)
    wins = [p["final_pnl"] for p in settled if p["final_pnl"] > 0]
    losses = [p["final_pnl"] for p in settled if p["final_pnl"] <= 0]
    span = (max(p["closed_ts"] for p in settled) - min(p["opened_ts"] for p in settled)) / 86400
    print(f"{len(settled)} settled positions over {span:.1f} days, {len(open_pos)} still open")
    print(f"staked ${staked:,.2f}  booked {money(pnl)} ({100 * pnl / staked:.1f}%)  "
          f"after slippage {money(real)} ({100 * real / staked:.1f}%)")
    print(f"{len(wins)} wins averaging {money(sum(wins) / len(wins))}, "
          f"{len(losses)} losses averaging {money(sum(losses) / len(losses))}, "
          f"win rate {100 * len(wins) / len(settled):.0f}%")
    top = sorted(settled, key=lambda p: -abs(p["final_pnl"]))[:5]
    print(f"the 5 biggest positions by |P&L| are {money(sum(p['final_pnl'] for p in top))} "
          f"of the {money(pnl)} total\n")

    table("BIGGEST MOVERS",
          [(f"{label(p['wallet'])}", money(p["final_pnl"]), f"{p['cost_basis']:,.0f}",
            f"{p['entry_price']:.3f}", str(p["title"])[:46]) for p in top[:8]],
          [("wallet", 20), ("P&L", 11), ("staked", 9), ("entry", 8), ("market", 48)])

    table("BY WALLET",
          bucketed(settled, lambda p: label(p["wallet"]),
                   sorted({label(p["wallet"]) for p in settled},
                          key=lambda w: -sum(p["final_pnl"] for p in settled
                                             if label(p["wallet"]) == w))),
          [("wallet", 20), ("n", 5), ("staked", 10), ("P&L", 11), ("per $", 9), ("won", 8)])

    comp = lambda p: (p["slug"] or "?").split("-")[0]
    table("BY COMPETITION",
          bucketed(settled, comp,
                   sorted({comp(p) for p in settled},
                          key=lambda c: -sum(1 for p in settled if comp(p) == c))),
          [("competition", 20), ("n", 5), ("staked", 10), ("P&L", 11), ("per $", 9), ("won", 8)])

    def price_bucket(p):
        e = p["entry_price"] or 0
        for lo, hi in ((0, 0.4), (0.4, 0.5), (0.5, 0.6), (0.6, 0.7), (0.7, 0.8), (0.8, 1.01)):
            if lo <= e < hi:
                return f"{lo:.2f}-{hi:.2f}"
        return "?"
    table("BY ENTRY PRICE",
          bucketed(settled, price_bucket,
                   ["0.00-0.40", "0.40-0.50", "0.50-0.60", "0.60-0.70", "0.70-0.80", "0.80-1.01"]),
          [("entry", 20), ("n", 5), ("staked", 10), ("P&L", 11), ("per $", 9), ("won", 8)])

    def size_bucket(p):
        c = p["cost_basis"] or 0
        for lo, hi, lab in ((0, 10, "under $10"), (10, 50, "$10-50"), (50, 150, "$50-150"),
                            (150, 400, "$150-400"), (400, 1e9, "$400+")):
            if lo <= c < hi:
                return lab
        return "?"
    table("BY OUR STAKE",
          bucketed(settled, size_bucket,
                   ["under $10", "$10-50", "$50-150", "$150-400", "$400+"]),
          [("stake", 20), ("n", 5), ("staked", 10), ("P&L", 11), ("per $", 9), ("won", 8)])

    def hold_bucket(p):
        h = (p["closed_ts"] or 0) - (p["opened_ts"] or 0)
        for lo, hi, lab in ((0, 3600, "under 1h"), (3600, 6 * 3600, "1-6h"),
                            (6 * 3600, 86400, "6-24h"), (86400, 1e9, "over a day")):
            if lo <= h < hi:
                return lab
        return "?"
    table("BY HOLDING TIME",
          bucketed(settled, hold_bucket, ["under 1h", "1-6h", "6-24h", "over a day"]),
          [("held", 20), ("n", 5), ("staked", 10), ("P&L", 11), ("per $", 9), ("won", 8)])

    # ---------------------------------------------------------------- slippage
    q = con.execute("""SELECT f.*, m.slug slug FROM fills f LEFT JOIN markets m
                              ON m.condition_id = f.condition_id
                       WHERE f.copied=1 AND f.side='BUY' AND f.quote_price IS NOT NULL""").fetchall()
    if q:
        sl = sorted((r["quote_price"] / r["price"] - 1.0) for r in q)
        mid = sl[len(sl) // 2]
        thin = sum(1 for r in q if r["quote_depth"] is not None
                   and r["paper_shares"] > r["quote_depth"])
        print(f"SLIPPAGE on {len(q)} quoted buys: median {100 * mid:+.1f}% on price, "
              f"{sum(1 for x in sl if x > 0)} worse / {sum(1 for x in sl if x < 0)} better, "
              f"worst {100 * sl[-1]:+.0f}%")
        print(f"  {thin} fill(s) bigger than the top of book; median delay behind them "
              f"{sorted(r['quote_lag'] for r in q if r['quote_lag'] is not None)[len(q) // 2]}s")
        by = {}
        for r in q:
            c = (r["slug"] or "?").split("-")[0]
            by.setdefault(c, []).append(r["quote_price"] / r["price"] - 1.0)
        rows = [(c, len(v), f"{100 * sorted(v)[len(v) // 2]:+.1f}%",
                 f"{100 * max(v):+.0f}%")
                for c, v in sorted(by.items(), key=lambda x: -len(x[1]))[:8]]
        table("  slippage by competition", rows,
              [("competition", 20), ("fills", 7), ("median", 10), ("worst", 10)])

    # ------------------------------------------------------------ candidate rules
    first = {}
    for r in con.execute("""SELECT wallet, token_id, ts, price, quote_price FROM fills
                            WHERE copied=1 AND side='BUY' ORDER BY ts"""):
        first.setdefault((r["wallet"], r["token_id"]), r)

    print("RULE 1 -- skip when the book has already moved against their price")
    print(f"  {'threshold':<14}{'skipped':>9}{'kept P&L':>12}{'skipped P&L':>14}"
          f"{'after slippage':>16}")
    for thr in (0.05, 0.10, 0.15, 0.20):
        drop = keep = drop_real = keep_real = 0.0
        n_drop = 0
        for p in settled:
            f = first.get((p["wallet"], p["token_id"]))
            moved = (f["quote_price"] / f["price"] - 1.0) if (f and f["quote_price"]) else 0.0
            r = p["real_final_pnl"] if p["real_final_pnl"] is not None else p["final_pnl"]
            if moved > thr:
                drop += p["final_pnl"]
                drop_real += r
                n_drop += 1
            else:
                keep += p["final_pnl"]
                keep_real += r
        print(f"  book {100 * thr:>3.0f}% worse{n_drop:>9}{money(keep):>12}"
              f"{money(drop):>14}{money(keep_real):>16}")
    print()

    print("RULE 2 -- both sides of the same market")
    sides = {}
    for p in settled + list(open_pos):
        sides.setdefault(p["condition_id"], set()).add(p["token_id"])
    both = [cid for cid, toks in sides.items() if len(toks) > 1]
    rows = []
    for cid in both:
        ps = [p for p in settled if p["condition_id"] == cid]
        if not ps:
            continue
        ws = {label(p["wallet"]) for p in ps}
        rows.append((str(ps[0]["title"])[:44], len(ps), ", ".join(sorted(ws))[:24],
                     money(sum(p["final_pnl"] for p in ps))))
    if rows:
        table(f"  {len(both)} market(s) where the bot held both outcomes", rows,
              [("market", 46), ("legs", 6), ("wallets", 26), ("P&L", 11)])
    else:
        print("  none\n")

    # ------------------------------------------------------- what got filtered
    rows = []
    for r in con.execute("""SELECT CASE
                                WHEN skip_reason LIKE 'entry %' THEN 'outside 0.30-0.90'
                                WHEN skip_reason LIKE 'their stake%' THEN 'their stake under $50'
                                WHEN skip_reason LIKE 'prop%' THEN 'prop market'
                                WHEN skip_reason LIKE 'competition%' THEN 'competition skipped'
                                WHEN skip_reason LIKE 'benched%' THEN 'wallet benched'
                                WHEN skip_reason LIKE 'token already%' THEN 'token cap full'
                                WHEN skip_reason LIKE 'sell with no%' THEN 'sell, nothing held'
                                ELSE 'other' END k,
                            COUNT(*) n, ROUND(SUM(their_usd)) usd
                     FROM fills WHERE copied=0 GROUP BY k ORDER BY n DESC"""):
        rows.append((r["k"], r["n"], f"{r['usd'] or 0:,.0f}"))
    table("FILLS NOT COPIED", rows, [("reason", 26), ("fills", 7), ("their $", 12)])
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
