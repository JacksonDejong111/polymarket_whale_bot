"""Is the losing-streak cooldown real, or an artefact of how it was tested?

sweep_wallet_risk.py found that skipping a wallet's new entries while its last K
resolved positions were all losses raised the return steadily as K fell: K=7
10.66% (unchanged), 5 10.67%, 4 10.97%, 3 11.28%, 2 12.44%, with the worst fold
improving too. A dose-response like that is more convincing than one good
setting, but four things could manufacture it, and each gets a test:

  timing leak     an outcome used before anyone could know it. Settlement times
                  are on-chain resolution, hours after the final whistle, so
                  this should already be conservative. Delaying every outcome
                  by up to a day tests it directly: a leak would vanish.
  one bad slate   positions from the same evening settle together, so two
                  "straight losses" may be one bad night. Outcomes settling
                  within 12 hours of each other are merged into one result.
  thinning        any rule dropping one position in six could move the return
                  by chance. The placebo skips after K straight WINS instead.
  one wallet      the interval of the change resamples whole wallets.

Plus the simplest form a live bot could run without tracking trades it did not
copy: after K straight losses among positions it DID copy, sit that wallet out
for a fixed period. Its history starts empty each fold, which slightly
understates how often it triggers.
"""

import bisect
import sys

import sweep_common as sc


def history(rows, delay=0, merge=None):
    """Per wallet, outcomes in the order they became known: [(known_ts, pnl)]."""
    by = {}
    for r in rows:
        if r["rts"] is not None:
            by.setdefault(r["w"], []).append((r["rts"] + delay, r["pnl"]))
    for w, h in by.items():
        h.sort()
        if merge:
            groups = []
            for t, p in h:
                if groups and t - groups[-1][2] <= merge:
                    groups[-1][0] = t
                    groups[-1][1] += p
                else:
                    groups.append([t, p, t])
            by[w] = [(t, p) for t, p, _ in groups]
    return by


def streak(test, hist, k, losses=True):
    """Split entries by whether the wallet's last k outcomes known before the
    entry were all losses -- or all wins, for the placebo."""
    keys = {w: [t for t, _ in h] for w, h in hist.items()}
    kept, dropped = [], []
    for r in test:
        h = hist.get(r["w"], [])
        n = bisect.bisect_left(keys.get(r["w"], []), r["ts"])
        recent = h[max(0, n - k):n]
        if len(recent) == k and all((p < 0) if losses else (p > 0) for _, p in recent):
            dropped.append(r)
        else:
            kept.append(r)
    return kept, dropped


def sit_out(test, k, hold):
    """After k straight losses among positions actually copied, copy nothing from
    that wallet for `hold` seconds."""
    kept, copied = [], {}
    for r in sorted(test, key=lambda x: x["ts"]):
        mine = sorted((t, p) for t, p in copied.get(r["w"], []) if t < r["ts"])
        blocked = any(
            r["ts"] - mine[j][0] < hold and all(p < 0 for _, p in mine[j - k + 1:j + 1])
            for j in range(k - 1, len(mine)))
        if not blocked:
            kept.append(r)
            if r["rts"] is not None:
                copied.setdefault(r["w"], []).append((r["rts"], r["pnl"]))
    return kept


def main():
    con = sc.connect()
    bad = sc.banned(con)
    wins = sc.windows()
    data = []
    for i in range(len(wins) - 1):
        tr, te = wins[i], wins[i + 1]
        ws = sc.ranked(con, tr[0], tr[1], bad)[:sc.N]
        data.append((sc.copy_rows(con, ws, tr[0], tr[1]), sc.copy_rows(con, ws, te[0], te[1])))
    base = [te for _, te in data]
    h = sc.HOUR

    groups = [
        ("REPRODUCE", [
            ("K=2, as found", lambda tr, te: streak(te, history(tr + te), 2)[0]),
            ("K=3, as found", lambda tr, te: streak(te, history(tr + te), 3)[0]),
        ]),
        ("TIMING LEAK -- every outcome treated as known later than it was", [
            ("K=2, outcomes known 3h late", lambda tr, te: streak(te, history(tr + te, 3 * h), 2)[0]),
            ("K=2, outcomes known 12h late", lambda tr, te: streak(te, history(tr + te, 12 * h), 2)[0]),
            ("K=2, outcomes known 24h late", lambda tr, te: streak(te, history(tr + te, 24 * h), 2)[0]),
            ("K=3, outcomes known 24h late", lambda tr, te: streak(te, history(tr + te, 24 * h), 3)[0]),
        ]),
        ("ONE BAD SLATE -- outcomes settling within 12h merged into one", [
            ("K=2, a slate counts once", lambda tr, te: streak(te, history(tr + te, 0, 12 * h), 2)[0]),
            ("K=3, a slate counts once", lambda tr, te: streak(te, history(tr + te, 0, 12 * h), 3)[0]),
        ]),
        ("PLACEBO -- skip after straight WINS instead", [
            ("K=2 straight wins", lambda tr, te: streak(te, history(tr + te), 2, losses=False)[0]),
            ("K=3 straight wins", lambda tr, te: streak(te, history(tr + te), 3, losses=False)[0]),
        ]),
        ("LIVE FORM -- sit out after losses among positions actually copied", [
            ("sit out 24h after 2 copied losses", lambda tr, te: sit_out(te, 2, 24 * h)),
            ("sit out 72h after 2 copied losses", lambda tr, te: sit_out(te, 2, 72 * h)),
            ("sit out 72h after 3 copied losses", lambda tr, te: sit_out(te, 3, 72 * h)),
        ]),
    ]

    lo, hi = sc.wallet_ci(base)
    print(f"walk-forward, {len(base)} folds, live rule as baseline")
    print(f"live rule 95% interval, resampling whole wallets: [{100 * lo:+.1f}%, {100 * hi:+.1f}%]\n")
    print(sc.header())
    print(sc.line("live rule", base, base))
    for title, variants in groups:
        print(f"\n{title}")
        for name, rule in variants:
            print(sc.line("  " + name, [rule(tr, te) for tr, te in data], base))

    dropped = [streak(te, history(tr + te), 2)[1] for tr, te in data]
    s = sc.summary(dropped)
    b = sc.summary(base)
    print(f"\npositions the K=2 rule skips: {s['n']:,} ({100 * s['cap'] / b['cap']:.0f}% of capital), "
          f"return {100 * s['ret']:+.2f}%, positive in {s['pos']}/{s['nf']} folds")
    print("  by fold: " + "  ".join(f"{100 * x:+.1f}%" if x is not None else "-" for x in s["fold"]))
    capw = {}
    for rows in dropped:
        for r in rows:
            capw[r["w"]] = capw.get(r["w"], 0.0) + r["cap"]
    tot = sum(capw.values())
    top = sorted(capw.items(), key=lambda x: -x[1])[:5]
    print(f"  skipped capital by wallet ({len(capw)} wallets): "
          + ", ".join(f"{w[:10]} {100 * c / tot:.0f}%" for w, c in top))

    print("\nThe effect is credible only if it survives the delays and the slate merge, the")
    print("placebo does nothing or hurts, and the interval of the change sits above zero.")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
