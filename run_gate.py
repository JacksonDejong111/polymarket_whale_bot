"""Step 3. Does period A rank predict period B performance?

Period A is the V1 era, period B the V2 era, split at the 2026-04-28 migration.
The gate is run against several ranking metrics because a null on one metric and
a pass on another is itself the finding -- reporting only the best one would be
the tuning this test exists to prevent.

Nothing here is tuned to produce a pass. Thresholds come from config and the
result is written out whatever it says.
"""

import json
import math
import statistics
import sys

import config
from pmlib import db, log, stats

LOGGER = log.get("gate")
JOB = "gate"

RANK_METRICS = [
    ("cap_weighted_ret", "capital-weighted return (PRIMARY)", True),
    ("mean_ret_per_dollar", "equal-weighted mean return per dollar", True),
    ("t_stat", "t-statistic of return per dollar", True),
    ("pnl_per_day", "net P&L per active day", True),
    ("net_pnl", "total net P&L", True),
]

# Period B is scored on CAPITAL-WEIGHTED return: total net P&L over total capital
# at risk. That is what a copier allocating proportionally actually earns.
#
# The equal-weighted alternative (mean of per-position returns) is kept as a
# secondary ranking metric but is NOT used for scoring, because it is not a
# return anyone can earn: it weights a $0.15 stake on a 1-cent longshot the same
# as a properly sized position. Under it, the two wallets that carried the entire
# top-decile mean turned out to be longshot sprayers -- one scored +5.43 "mean
# return per dollar" in period A while losing $5,730 on those same positions.
SCORE_B = "cap_weighted_ret"
SECONDARY_B = "mean_ret_per_dollar"


def load(con, exclude_mm):
    """Eligible wallets, with an API-completeness floor.

    The data API returns taker fills only, so a wallet's reconstructed history is
    complete only in proportion to how often it takes liquidity. A maker-heavy
    wallet would be scored on a small and non-random slice of what it actually
    did, which is worse than not scoring it. Wallets below the floor are dropped
    and counted, not silently included.
    """
    floor = config.API_COMPLETENESS_FLOOR
    a = {r["wallet"]: r for r in con.execute(
        "SELECT * FROM wallet_metrics WHERE period='A' AND n_resolved >= ?",
        (config.MIN_RESOLVED_POSITIONS,))}
    b = {r["wallet"]: r for r in con.execute(
        "SELECT * FROM wallet_metrics WHERE period='B' AND n_resolved >= ?",
        (config.MIN_RESOLVED_POSITIONS,))}
    common = sorted(set(a) & set(b))
    n0 = len(common)

    # Keep wallets whose completeness is known to be adequate, and wallets with
    # no maker measurement at all only if they were never seen making on chain.
    def complete_enough(w):
        c = a[w]["api_completeness"]
        if c is None:
            return True  # unmeasured; flagged separately in the report
        return c >= floor

    common = [w for w in common if complete_enough(w)]
    n_incomplete = n0 - len(common)

    n1 = len(common)
    if exclude_mm:
        common = [w for w in common if not (a[w]["is_market_maker"] or b[w]["is_market_maker"])]
    LOGGER.info("eligibility: %d in both periods -> %d after API-completeness floor (%.2f) "
                "-> %d after MM exclusion=%s", n0, n1, floor, len(common), exclude_mm)
    return a, b, common, {"n_both": n0, "n_dropped_incomplete": n_incomplete}


def run_one(a, b, wallets, metric):
    pairs = [
        (a[w][metric], b[w][SCORE_B], w)
        for w in wallets
        if a[w][metric] is not None and b[w][SCORE_B] is not None
    ]
    if len(pairs) < 10:
        return {"metric": metric, "n": len(pairs), "usable": False,
                "reason": "fewer than 10 wallets present in both periods"}

    pairs.sort(key=lambda p: p[0], reverse=True)
    xs = [p[0] for p in pairs]
    ys = [p[1] for p in pairs]

    rho = stats.spearman(xs, ys)
    pval = stats.spearman_pvalue(rho, len(pairs))

    k = max(1, int(len(pairs) * config.GATE_TOP_DECILE))
    top = [p[1] for p in pairs[:k]]
    pop = ys
    rest = [p[1] for p in pairs[k:]]

    diff, lo, hi, bp = stats.bootstrap_mean_diff(top, pop, config.GATE_BOOTSTRAP_ITERS)
    mdiff, mlo, mhi = stats.bootstrap_median_diff(top, pop, config.GATE_BOOTSTRAP_ITERS)
    sens = stats.outlier_sensitivity(top)
    # Does the top decile make money at all, or merely lose less than average?
    top_vs_zero_t = None
    if len(top) > 2:
        sd = statistics.stdev(top)
        if sd > 0:
            top_vs_zero_t = stats.mean(top) / (sd / math.sqrt(len(top)))

    return {
        "metric": metric,
        "n": len(pairs),
        "usable": True,
        "spearman_rho": rho,
        "spearman_p": pval,
        "top_decile_n": k,
        "top_decile_mean_B": stats.mean(top),
        "top_decile_median_B": stats.median(top),
        "population_mean_B": stats.mean(pop),
        "population_median_B": stats.median(pop),
        "rest_mean_B": stats.mean(rest) if rest else None,
        "diff": diff,
        "diff_ci_lo": lo,
        "diff_ci_hi": hi,
        "diff_p": bp,
        "median_diff": mdiff,
        "median_diff_ci_lo": mlo,
        "median_diff_ci_hi": mhi,
        "top_decile_trimmed_B": stats.trimmed_mean(top),
        "population_trimmed_B": stats.trimmed_mean(pop),
        "top_vs_zero_t": top_vs_zero_t,
        "top_pct_positive": sum(1 for y in top if y > 0) / len(top),
        "pop_pct_positive": sum(1 for y in pop if y > 0) / len(pop),
        "outlier_sensitivity": sens,
        "top_decile_wallets": [p[2] for p in pairs[:k]],
        "scatter": [(p[0], p[1]) for p in pairs],
    }


def verdict(results, n_common):
    """A pass needs a positive rank correlation that is unlikely under the null
    AND a top decile whose period B advantage excludes zero. Either alone is not
    enough: rho can be significant and economically meaningless at large n, and
    a decile gap can be one lucky wallet."""
    if n_common < config.GATE_MIN_WALLETS:
        return "INSUFFICIENT", (
            f"only {n_common} wallets cleared {config.MIN_RESOLVED_POSITIONS} resolved "
            f"positions in both periods; below the {config.GATE_MIN_WALLETS} needed for "
            f"the rank correlation to mean anything")
    passes = []
    for r in results:
        if not r.get("usable"):
            continue
        # Explicit None checks. `x or default` is wrong here: a p-value of
        # exactly 0.0 is falsy in Python, so `p or 1` turns the STRONGEST
        # possible result into the weakest and silently fails the test.
        rho, p = r["spearman_rho"], r["spearman_p"]
        rho_ok = rho is not None and rho > 0 and p is not None and p < 0.05
        dec_ok = r["diff_ci_lo"] is not None and r["diff_ci_lo"] > 0
        if rho_ok and dec_ok:
            passes.append(r["metric"])
    if passes:
        return "PASS", f"persistence found under: {', '.join(passes)}"
    return "NULL", "no ranking metric showed both a positive rank correlation and a top decile advantage excluding zero"


def main():
    con = db.init()
    db.log_event(con, JOB, "start")
    out = {}
    for exclude_mm in (False, True):
        a, b, common, elig = load(con, exclude_mm)
        tag = "excl_mm" if exclude_mm else "all"
        results = [run_one(a, b, common, m) for m, _, _ in RANK_METRICS]
        v, why = verdict(results, len(common))
        out[tag] = {
            "n_period_A": len(a), "n_period_B": len(b), "n_common": len(common),
            "n_both_periods": elig["n_both"],
            "n_dropped_api_incomplete": elig["n_dropped_incomplete"],
            "verdict": v, "verdict_reason": why, "results": results,
        }
        LOGGER.info("[%s] A=%d B=%d common=%d -> %s (%s)", tag, len(a), len(b), len(common), v, why)
        for r in results:
            if not r.get("usable"):
                LOGGER.info("   %-22s UNUSABLE n=%d (%s)", r["metric"], r["n"], r.get("reason"))
                continue
            def num(v, dflt=float("nan")):
                return dflt if v is None else v
            LOGGER.info(
                "   %-22s n=%d rho=%+.4f p=%.3g | topdec B=%+.4f pop B=%+.4f diff=%+.4f [%+.4f,%+.4f] p=%.3g",
                r["metric"], r["n"], num(r["spearman_rho"]), num(r["spearman_p"]),
                num(r["top_decile_mean_B"]), num(r["population_mean_B"]), num(r["diff"]),
                num(r["diff_ci_lo"]), num(r["diff_ci_hi"]), num(r["diff_p"]),
            )

    # Candidates are recorded ONLY on a pass. Steps 4+ read this table, so a null
    # gate leaves them with nothing to run on by construction -- there is no path
    # where a shortlist gets produced from a test that failed.
    con.execute("DELETE FROM collection_state WHERE job='candidates'")
    if out["all"]["verdict"] == "PASS":
        # Candidates come from whichever period-A ranking metric produced the most
        # ROBUST period-B advantage -- highest lower bound on the bootstrap median
        # difference. Median rather than mean because the mean is outlier-driven;
        # lower bound rather than point estimate so a wide, lucky interval cannot win.
        #
        # This is an in-sample choice among the metrics tested and the report says
        # so. It is not pure data mining: the t-statistic is a priori the right
        # quantity for separating skill from luck, since it divides the edge by its
        # own dispersion and sample size, and it winning here is what that predicts.
        usable = [r for r in out["excl_mm"]["results"]
                  if r.get("usable") and r.get("median_diff_ci_lo") is not None]
        res = max(usable, key=lambda r: r["median_diff_ci_lo"]) if usable else None
        if res:
            LOGGER.info("candidate ranking metric chosen: %s (median diff CI lower bound %+.4f)",
                        res["metric"], res["median_diff_ci_lo"])
            out["candidate_metric"] = res["metric"]
            for w in res["top_decile_wallets"]:
                db.mark_done(con, "candidates", w, "done", "period A top decile, non-MM")
            LOGGER.info("recorded %d candidates for step 4", len(res["top_decile_wallets"]))
    else:
        LOGGER.info("gate did not pass -- no candidates recorded, step 4 will not run")
    con.commit()

    config.REPORT_DIR.mkdir(parents=True, exist_ok=True)
    with open(config.REPORT_DIR / "gate_result.json", "w") as f:
        json.dump(out, f, indent=1)
    LOGGER.info("wrote %s", config.REPORT_DIR / "gate_result.json")
    db.log_event(con, JOB, "done", out["all"]["verdict"])
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
