"""The market-maker filter is not actually filtering. Does fixing it matter?

The panel was supposed to exclude maker-heavy wallets for two reasons. Their API
history is incomplete -- the data API returns taker fills only, so a wallet that
mostly makes has most of its activity missing from the P&L it is ranked on. And a
maker's edge is not copyable: by the time a resting order is hit, the maker is
quoting the other side.

The filter as written excludes `is_market_maker=1` or `api_completeness < 0.65`.
Both come from `wallet_metrics`, where maker share is NULL unless the sampler got
at least MAKER_PCT_MIN_SAMPLE transactions -- and for eight of the ten wallets
currently followed it is NULL, so they were never screened at all. Measured on
chain over three days, the top-ranked wallet is 90% maker.

The unbiased block sample in `discovery_samples` has a reading for most of the
panel even where `wallet_metrics` does not, from the same collection that built
the panel. This re-ranks with that reading used as the screen the research
intended, and scores it on the recommended configuration across six schedules.

The samples are small -- often under fifteen fills -- so treat this as a test of
the filter's direction, not a precise measurement of any one wallet.
"""

import sys

import sweep_common as sc
from sweep_final import OFFSETS, comp, losing_comps
from sweep_settle_window import iso
from sweep_streak_robust import history, streak

N = 10
LOOKBACK = 180
MAX_DAYS = 7


def maker_screen(con, limit, min_sample, drop_unmeasured):
    """Wallets to exclude on their sampled maker share."""
    out = set()
    for r in con.execute(
            "SELECT wallet, fills_seen, maker_seen FROM discovery_samples"):
        seen = r["fills_seen"] or 0
        if seen < min_sample:
            if drop_unmeasured:
                out.add(r["wallet"])
            continue
        if (r["maker_seen"] or 0) / seen > limit:
            out.add(r["wallet"])
    return out


def run(con, bad, wins, extra):
    """The recommended configuration, with `extra` wallets excluded from ranking."""
    start = wins[1][0]
    step = wins[1][0] - wins[0][0]
    nf = len(wins) - 1
    banned = bad | extra
    per = []
    for off in OFFSETS:
        folds = [[] for _ in range(nf)]
        cuts = sc.schedule(wins, 61, off)
        for t, t1 in zip(cuts, cuts[1:]):
            ws = sc.ranked(con, t - LOOKBACK * sc.DAY, t, banned, known_by=t)[:N]
            if not ws:
                continue
            train = sc.copy_rows(con, ws, t - LOOKBACK * sc.DAY, t)
            test = sc.copy_rows(con, ws, t, t1)
            skip = {(r["w"], r["tok"]) for r in streak(test, history(train + test), 2)[1]}
            losers = losing_comps(train, t)
            for r in test:
                end = iso(r["end_date"])
                if end and (end - r["ts"]) / 86400.0 > MAX_DAYS:
                    continue
                if (r["w"], r["tok"]) in skip or comp(r) in losers:
                    continue
                folds[int((r["ts"] - start) // step)].append(r)
        per.append(folds)
    return per


def stats(per):
    rets, exb, pos = [], [], []
    for folds in per:
        allr = [r for f in folds for r in f]
        cap = sum(r["cap"] for r in allr)
        if cap <= 0:
            continue
        rets.append(sum(r["pnl"] for r in allr) / cap)
        pos.append(len(allr) / len(folds))
        p = c = 0.0
        for f in folds:
            by = {}
            for r in f:
                d = by.setdefault(r["w"], [0.0, 0.0])
                d[0] += r["pnl"]
                d[1] += r["cap"]
            if not by:
                continue
            best = max(by, key=lambda w: by[w][0])
            p += sum(v[0] for v in by.values()) - by[best][0]
            c += sum(v[1] for v in by.values()) - by[best][1]
        exb.append(p / c if c else 0.0)
    return (sum(rets) / len(rets), min(rets), sum(1 for x in rets if x > 0), len(rets),
            sum(exb) / len(exb), sum(pos) / len(pos))


def main():
    con = sc.connect()
    bad = sc.banned(con)
    wins = sc.windows()
    panel = {r["wallet"] for r in con.execute("SELECT DISTINCT wallet FROM discovery_samples")}

    print(f"ten wallets, {LOOKBACK}-day lookback on settled outcomes, both skip rules, "
          f"{MAX_DAYS}-day settle window, {len(OFFSETS)} schedule phases\n")
    print(f"{'screen':<40}{'excluded':>10}{'mean':>8}{'worst':>8}{'phases+':>9}"
          f"{'ex-best':>9}{'positions/fold':>16}")
    print("-" * 100)
    for name, limit, min_sample, drop_unmeasured in (
            ("as it runs today (no maker screen)", None, 0, False),
            ("sampled maker share over 50%", 0.50, 5, False),
            ("sampled maker share over 35%", 0.35, 5, False),
            ("over 35%, needs 8+ sampled fills", 0.35, 8, False),
            ("over 35%, unmeasured also dropped", 0.35, 5, True)):
        extra = set() if limit is None else maker_screen(con, limit, min_sample, drop_unmeasured)
        mean, worst, ok, nf, exb, pos = stats(run(con, bad, wins, extra))
        print(f"{name:<40}{len(extra & panel):>10,}{100 * mean:>7.2f}%{100 * worst:>7.2f}%"
              f"{f'{ok}/{nf}':>9}{100 * exb:>8.2f}%{pos:>16,.0f}")
    print("\n'excluded' counts wallets removed from the eligible panel, not from the top ten.")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
