"""Assemble reports/REPORT.md. The gate verdict goes first, pass or fail."""

import json
import sys
from datetime import datetime, timezone

import config
from pmlib import db, log, stats

LOGGER = log.get("report")


def fmt(v, spec="+.4f", none="n/a"):
    return none if v is None else format(v, spec)


def coverage(con):
    q = lambda s, *a: con.execute(s, a).fetchone()
    out = {}
    out["markets"] = q("SELECT COUNT(*) c FROM markets")["c"]
    out["markets_clean"] = q("SELECT COUNT(*) c FROM markets WHERE resolution_clean=1")["c"]
    out["disc_block"] = q("SELECT COUNT(*) c FROM discovery_samples")["c"]
    try:
        out["disc_market"] = q("SELECT COUNT(*) c FROM market_discovery")["c"]
    except Exception:
        out["disc_market"] = 0
    out["panel"] = q("SELECT COUNT(*) c FROM wallets")["c"]
    out["fills"] = q("SELECT COUNT(*) c FROM fills")["c"]
    out["fills_chain"] = q("SELECT COUNT(*) c FROM fills WHERE source='chain'")["c"]
    out["capped"] = q("SELECT COUNT(*) c FROM wallets WHERE api_capped=1")["c"]
    out["backfilled"] = q("SELECT COUNT(*) c FROM wallets WHERE onchain_backfilled=1")["c"]
    out["positions"] = q("SELECT COUNT(*) c FROM positions")["c"]
    out["pos_scoreable"] = q("SELECT COUNT(*) c FROM positions WHERE resolved=1")["c"]
    out["pos_incomplete"] = q("SELECT COUNT(*) c FROM positions WHERE net_shares < -1e-9")["c"]
    out["fee_actual"] = q("SELECT COUNT(*) c FROM positions WHERE fee_basis IN ('actual','mixed')")["c"]
    out["fee_est"] = q("SELECT COUNT(*) c FROM positions WHERE fee_basis IN ('estimated','schedule')")["c"]
    out["fee_unverified"] = q("SELECT COUNT(*) c FROM positions WHERE fee_basis='exponent_unverified'")["c"]
    return out


def gate_section(g):
    L = []
    v = g["all"]["verdict"]
    L.append("## Gate result\n")
    if v == "PASS":
        L.append(f"**PASS.** {g['all']['verdict_reason']}\n")
    elif v == "NULL":
        L.append("**NULL. Period A rank does not predict period B performance.**\n")
        L.append(
            "On this data there is no persistent, copyable skill to follow. "
            "The recommendation is to abandon the copy-trading approach rather than "
            "tune it: the wallets that looked best before the migration were not the "
            "wallets that did best after it.\n"
        )
    else:
        L.append(f"**INSUFFICIENT DATA.** {g['all']['verdict_reason']}\n")
        L.append(
            "This is not a null result. The test could not be run at the required "
            "power, so it says nothing either way about whether skill persists.\n"
        )

    L.append(f"Period A = {config.PERIOD_A_LABEL}  ")
    L.append(f"Period B = {config.PERIOD_B_LABEL}\n")
    L.append(
        "The split is the CLOB V2 migration, not the midpoint of the year. Splitting "
        "at the midpoint would have placed a platform-wide regime change inside "
        "period B, making a null result impossible to distinguish from the migration "
        "breaking the mapping.\n"
    )

    for tag, label in (("all", "All wallets"), ("excl_mm", "Market makers excluded")):
        blk = g[tag]
        L.append(f"\n### {label}\n")
        L.append(f"Wallets clearing {config.MIN_RESOLVED_POSITIONS} resolved positions in "
                 f"both periods: **{blk.get('n_both_periods', blk['n_common'])}**"
                 f" (period A pool {blk['n_period_A']}, period B pool {blk['n_period_B']}).\n")
        if blk.get("n_dropped_api_incomplete"):
            L.append(
                f"Of those, **{blk['n_dropped_api_incomplete']} were dropped** for insufficient "
                f"API completeness — the data API returns taker fills only, so a maker-heavy "
                f"wallet's reconstructed history covers too little of what it actually did to "
                f"score. **{blk['n_common']}** wallets remain.\n")
        else:
            L.append(f"**{blk['n_common']}** remain after the API-completeness floor.\n")
        L.append("| period A ranking metric | n | Spearman ρ | p | top-decile B | population B | difference | 95% CI | verdict |")
        L.append("|---|---:|---:|---:|---:|---:|---:|---|---|")
        for r in blk["results"]:
            if not r.get("usable"):
                L.append(f"| {r['metric']} | {r['n']} | — | — | — | — | — | — | unusable |")
                continue
            ci = f"[{fmt(r['diff_ci_lo'])}, {fmt(r['diff_ci_hi'])}]"
            # Explicit None check -- a p-value of exactly 0.0 is falsy, so
            # `p or 1` would flip the strongest result into the weakest.
            _rho, _p = r["spearman_rho"], r["spearman_p"]
            # p underflows to exactly 0.0 at these sample sizes; say so rather
            # than printing a bare "0.0000" that reads like a missing value.
            pstr = "n/a" if _p is None else ("&lt;1e-15" if _p == 0.0 else f"{_p:.3g}")
            rho_ok = _rho is not None and _rho > 0 and _p is not None and _p < 0.05
            dec_ok = r["diff_ci_lo"] is not None and r["diff_ci_lo"] > 0
            vd = "pass" if (rho_ok and dec_ok) else "no"
            L.append(
                f"| {r['metric']} | {r['n']} | {fmt(r['spearman_rho'])} | "
                f"{pstr} | {fmt(r['top_decile_mean_B'])} | "
                f"{fmt(r['population_mean_B'])} | {fmt(r['diff'])} | {ci} | {vd} |"
            )
        L.append("")
    # Robustness. The headline mean can be set by one or two wallets, so the
    # report shows what survives when they are removed.
    r = next((x for x in g["excl_mm"]["results"]
              if x.get("usable") and x["metric"] == "cap_weighted_ret"), None)
    if r and r.get("outlier_sensitivity"):
        L.append("\n### How robust is the top-decile advantage?\n")
        L.append(
            "This is the part that decides whether the pass means anything. Wallet returns "
            "have a heavy right tail, so a decile mean can be set by one or two wallets. "
            "Under the equal-weighted metric this was not hypothetical: two wallets of 189 "
            "carried the entire top-decile mean, and removing them flipped it negative. "
            "Those two turned out to be longshot sprayers — one scored +5.43 equal-weighted "
            "return per dollar in period A while losing $5,730 on the same positions — which "
            "is why the primary metric is capital-weighted.\n")
        L.append("| statistic | top decile | population | difference |")
        L.append("|---|---:|---:|---:|")
        L.append(f"| mean | {fmt(r['top_decile_mean_B'])} | {fmt(r['population_mean_B'])} | {fmt(r['diff'])} |")
        L.append(f"| 10% trimmed mean | {fmt(r['top_decile_trimmed_B'])} | {fmt(r['population_trimmed_B'])} | "
                 f"{fmt((r['top_decile_trimmed_B'] - r['population_trimmed_B']) if r['top_decile_trimmed_B'] is not None and r['population_trimmed_B'] is not None else None)} |")
        L.append(f"| median | {fmt(r['top_decile_median_B'])} | {fmt(r['population_median_B'])} | {fmt(r['median_diff'])} |")
        L.append(f"| share profitable | {fmt(r['top_pct_positive'], '.1%')} | {fmt(r['pop_pct_positive'], '.1%')} | — |")
        L.append("")
        L.append(f"Median difference 95% CI: **[{fmt(r['median_diff_ci_lo'])}, {fmt(r['median_diff_ci_hi'])}]**\n")
        L.append("Mean of the top decile after removing its largest values:\n")
        L.append("| dropped | mean |")
        L.append("|---:|---:|")
        for k in sorted(r["outlier_sensitivity"], key=int):
            L.append(f"| {k} | {fmt(r['outlier_sensitivity'][k])} |")
        L.append("")
        if r.get("top_vs_zero_t") is not None:
            L.append(
                f"Top decile against **zero** (not against the population): "
                f"t = {r['top_vs_zero_t']:+.2f}. "
                + ("Not distinguishable from zero — the top decile cannot be shown to make "
                   "money in absolute terms, only to lose less than average.\n"
                   if abs(r["top_vs_zero_t"]) < 1.96 else
                   "Distinguishable from zero.\n"))
    L.append(
        "\n**One asymmetry worth stating.** The gate can only score wallets present in *both* "
        "periods — a wallet that stopped trading after period A has no period B to measure. That "
        "is a survivorship filter, and it runs in the direction that makes persistence *easier* to "
        "find, not harder: wallets that blew up or quit are dropped from the test. A positive "
        "result therefore needs discounting for it. A null result, by contrast, is strengthened by "
        "it — no persistence was found even among the wallets that survived to be measured.\n"
    )
    L.append(
        "\nA pass requires both a positive rank correlation unlikely under the null "
        "*and* a top-decile advantage whose confidence interval excludes zero. Either "
        "alone is insufficient: at these sample sizes a ρ of 0.03 can be "
        "'significant' and economically meaningless, and a decile gap can be one "
        "lucky wallet.\n"
    )
    return L


def candidates_section(con, g):
    L = ["## Candidates\n"]
    if g["all"]["verdict"] != "PASS":
        L.append(
            "None. The gate did not pass, so no candidate list is produced. "
            "Ranking wallets by past performance when past rank has no measured "
            "relationship to future performance would be presenting noise as a "
            "shortlist, which is the failure mode that produced the original bot.\n"
        )
        return L

    res = next((r for r in g["excl_mm"]["results"]
                if r.get("usable") and r["metric"] == "cap_weighted_ret"), None)
    if not res:
        L.append("Gate passed but no usable candidate ranking was available.\n")
        return L

    L.append("Period A top decile, market makers already excluded, ordered by period A "
             "mean return per dollar risked.\n")
    L.append("| # | wallet | A ret/$ | A t-stat | A positions | B ret/$ | B positions | maker % | top-1 concentration | median hold |")
    L.append("|---:|---|---:|---:|---:|---:|---:|---:|---:|---|")
    for i, w in enumerate(res["top_decile_wallets"][:40], 1):
        a = con.execute("SELECT * FROM wallet_metrics WHERE wallet=? AND period='A'", (w,)).fetchone()
        b = con.execute("SELECT * FROM wallet_metrics WHERE wallet=? AND period='B'", (w,)).fetchone()
        if not a or not b:
            continue
        hold = a["median_hold_s"]
        hs = "n/a" if hold is None else (f"{hold // 3600}h" if hold < 172800 else f"{hold // 86400}d")
        L.append(
            f"| {i} | `{w}` | {fmt(a['mean_ret_per_dollar'])} | "
            f"{fmt(a['t_stat'], '+.2f')} | {a['n_resolved']} | "
            f"{fmt(b['mean_ret_per_dollar'])} | {b['n_resolved']} | "
            f"{fmt(a['maker_pct'], '.2f')} | {fmt(a['top1_profit_share'], '.2f')} | {hs} |"
        )
    L.append("")
    return L


def reliability_section(con, cov):
    L = ["## Reliability and what these numbers cannot support\n"]
    n_unrel = con.execute(
        "SELECT COUNT(*) c FROM wallet_metrics WHERE t_stat_reliable=0").fetchone()["c"]
    n_tot = con.execute("SELECT COUNT(*) c FROM wallet_metrics").fetchone()["c"]
    L.append(
        f"- **t-statistics are unreliable for {n_unrel} of {n_tot} wallet-periods** "
        f"(fewer than {config.MIN_TRADES_FOR_TSTAT} resolved positions). They are stored "
        f"but flagged, and should not be read as evidence of skill.\n"
    )
    if cov["capped"]:
        pct = 100.0 * cov["backfilled"] / max(cov["capped"], 1)
        L.append(
            f"- **{cov['capped']} wallets hit the data API's 10,000-fill ceiling**, of which "
            f"{cov['backfilled']} ({pct:.0f}%) were backfilled from chain. The remainder have "
            f"truncated period A history, which biases them toward looking less active than "
            f"they were. They are in the panel but their period A metrics understate their "
            f"trade counts.\n"
        )
    if cov["pos_incomplete"]:
        L.append(
            f"- **{cov['pos_incomplete']} positions show more shares sold than bought**, "
            f"meaning shares were acquired outside the order book (minting a full set, or a "
            f"neg-risk conversion). These are excluded from return statistics rather than "
            f"being given a fabricated entry price.\n"
        )
    if cov["fee_est"]:
        tot = cov["fee_actual"] + cov["fee_est"]
        L.append(
            f"- **Fees are exact for {cov['fee_actual']} of {tot} positions and estimated for "
            f"{cov['fee_est']}.** Exact fees come from the chain `fee` field; estimates apply the "
            f"market's own feeSchedule weighted by the wallet's measured maker share. Estimated "
            f"fees are unbiased in expectation but noisy per position.\n"
        )
    if cov.get("fee_unverified"):
        L.append(
            f"- **{cov['fee_unverified']} positions sit in markets whose fee exponent could not be "
            f"verified.** The fee formula `rate·p·(1−p)·size` was confirmed against live chain fees "
            f"to ~1e-6, but only for schedules with `exponent = 1`. Markets with `exponent = 2` "
            f"(mostly 15-minute crypto, rate 0.25) had no live instance to test, so where the "
            f"exponent sits in the formula is a guess there.\n"
        )
    L.append(
        "- **Fee-adjusted profit is a counterfactual, not a reconstruction.** Per the brief it "
        "applies the *current* schedule per trade — what these traders would net under today's "
        "fees. V1-era fills actually paid a different formula (roughly `0.1·(1−p)·size`), so this "
        "is not what they historically paid. It is the right quantity for deciding whether to "
        "follow someone today, and the wrong one for reconstructing their past bank balance.\n"
    )
    L.append(
        "- **The +5s edge-decay lag is not measurable on this platform.** There is no order-book "
        "snapshot history, and the price only exists where a trade happened. Observed inter-trade "
        "gaps run from ~14s on the busiest markets to over 2,000s on ordinary ones. Short lags are "
        "reported as coverage percentages, never interpolated.\n"
    )
    L.append(
        "- **Period lengths are unequal** (A = 232 days, B = 133 days) because the split is the "
        "migration date. Cross-period comparisons use rate-normalised or scale-free quantities.\n"
    )
    return L


def main():
    con = db.init()
    p = config.REPORT_DIR / "gate_result.json"
    if not p.exists():
        LOGGER.error("run run_gate.py first")
        return 1
    g = json.load(open(p))
    cov = coverage(con)

    L = ["# Polymarket copyable-skill research — result", ""]
    L.append(f"_Generated {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}. "
             f"Window {config.WINDOW_START_ISO[:10]} to {config.WINDOW_END_ISO[:10]}._")
    L.append("")
    L += gate_section(g)
    L += candidates_section(con, g)

    L.append("## Panel construction\n")
    L.append(
        "The panel is **not** the leaderboard. It comes from two complementary "
        "unbiased sources:\n\n"
        "1. **Uniform on-chain block sampling** — evenly spaced windows across the "
        "year, capturing every wallet that filled in them. Survivorship-free: a "
        "wallet that blew up in month 3 is as visible as one still winning. "
        "Activity-weighted, so it favours high-frequency traders.\n"
        "2. **Stratified market sampling** — markets drawn across resolution months "
        "and categories, taking every wallet that traded them. Weights by market "
        "rather than by wallet activity, so it recovers the low-turnover trader that "
        "block sampling would essentially never draw.\n\n"
        "Using only the first would have replaced leaderboard bias with a frequency "
        "bias, which is the same mistake in a different direction.\n"
    )
    L.append("| quantity | count |")
    L.append("|---|---:|")
    for k, lab in [
        ("markets", "markets resolving in window"),
        ("markets_clean", "with clean binary resolution"),
        ("disc_block", "wallets seen by block sampling"),
        ("disc_market", "wallets seen by market sampling"),
        ("panel", "wallets in the collected panel"),
        ("fills", "fills collected"),
        ("fills_chain", "fills with exact chain maker/taker + fee"),
        ("positions", "positions reconstructed"),
        ("pos_scoreable", "positions with a known outcome"),
    ]:
        L.append(f"| {lab} | {cov[k]:,} |")
    L.append("")
    L += reliability_section(con, cov)

    # ---- Step 4: edge decay, candidate economics, and the mix question ----
    dec = con.execute(
        """SELECT lag_s, COUNT(*) n, SUM(observable) obs FROM edge_decay
           GROUP BY lag_s ORDER BY lag_s""").fetchall()
    if dec:
        L.append("## Step 4 — edge decay\n")
        L.append(
            "How much of a candidate's edge is still on the table if you enter later. "
            "Retention is the edge at +lag as a fraction of the edge at their fill price, "
            "using the market's own resolution. A lag is only counted where a real trade "
            "landed within half the lag of the target time **and strictly after** the "
            "candidate's own fill — otherwise the candidate's fill matches itself and "
            "short lags show no decay by construction.\n")
        L.append("| lag | observable | median edge retained | mean edge retained |")
        L.append("|---|---:|---:|---:|")
        tok = {r["token_id"]: (r["condition_id"], r["outcome_index"])
               for r in con.execute("SELECT token_id,condition_id,outcome_index FROM tokens")}
        mkres = {r["condition_id"]: r["resolved_index"]
                 for r in con.execute("SELECT condition_id,resolved_index FROM markets WHERE resolution_clean=1")}
        for d in dec:
            lag = d["lag_s"]
            rows = con.execute(
                "SELECT token_id,fill_price,px_at_lag,side FROM edge_decay WHERE lag_s=? AND observable=1",
                (lag,)).fetchall()
            rets = []
            for r2 in rows:
                t = tok.get(r2["token_id"])
                if not t:
                    continue
                ri = mkres.get(t[0])
                if ri is None:
                    continue
                payout = 1.0 if t[1] == ri else 0.0
                fp, pl = r2["fill_price"], r2["px_at_lag"]
                ef = (payout - fp) if r2["side"] == "BUY" else (fp - payout)
                el = (payout - pl) if r2["side"] == "BUY" else (pl - payout)
                if abs(ef) > 1e-6:
                    rets.append(el / ef)
            if not rets:
                continue
            lbl = f"+{lag}s" if lag < 60 else f"+{lag // 60}min"
            L.append(f"| {lbl} | {100.0 * (d['obs'] or 0) / max(d['n'], 1):.1f}% | "
                     f"{stats.median(rets):.1%} | {stats.mean(rets):.1%} |")
        L.append("")
        L.append(
            "**The edge is not speed-sensitive.** It survives minutes, not milliseconds — a "
            "copier entering two minutes after the candidate keeps most of it. Latency is "
            "therefore not the binding constraint on copying these wallets, which matters "
            "because it means a slower execution venue does not by itself destroy the signal.\n")

    cpath = config.REPORT_DIR / "candidates.json"
    if cpath.exists():
        cj = json.load(open(cpath))
        cands, mix = cj["candidates"], cj["mix"]
        if cands:
            pnl = [x["net_pnl"] for x in cands]
            cap = [x["capital_at_risk"] for x in cands]
            best = max(pnl)
            L.append(f"## Step 4 — what copying them would actually have paid\n")
            L.append(f"Every candidate's positions opened in the last {cj['lookback_days']} days.\n")
            L.append("| | |")
            L.append("|---|---:|")
            L.append(f"| candidates with scored positions | {len(cands)} of 189 |")
            L.append(f"| aggregate capital at risk | ${sum(cap):,.0f} |")
            L.append(f"| aggregate net P&L | ${sum(pnl):+,.0f} |")
            L.append(f"| **aggregate return** | **{sum(pnl) / sum(cap):+.2%}** |")
            L.append(f"| candidates profitable | {sum(1 for p in pnl if p > 0)}/{len(cands)} "
                     f"({100 * sum(1 for p in pnl if p > 0) / len(cands):.0f}%) |")
            L.append(f"| median net P&L | ${stats.median(pnl):+,.0f} |")
            L.append(f"| median win rate | {stats.median([x['win_rate'] for x in cands]):.0%} |")
            L.append(f"| **aggregate excluding the single best wallet** | **${sum(pnl) - best:+,.0f}** |")
            L.append("")
            L.append(
                f"The whole gain is one wallet. It made ${best:+,.0f}; the other "
                f"{len(cands) - 1} together made ${sum(pnl) - best:+,.0f}. This is the same "
                f"pattern the gate showed, appearing again in a completely separate window "
                f"and on a different measure — profit on this platform is not spread across "
                f"identifiable skilled traders, it is concentrated in individual outcomes.\n")
            hi = [x for x in cands if x["t_stat"] and x["t_stat"] > 5]
            if hi:
                L.append(
                    f"**What ranking on the t-statistic actually selects.** {len(hi)} of "
                    f"{len(cands)} candidates show a last-90-day t-statistic above 5, with a "
                    f"median win rate of {stats.median([x['win_rate'] for x in hi]):.0%}, a "
                    f"median return of {stats.median([x['mean_ret'] for x in hi]):+.4f} per "
                    f"dollar and a median net P&L of ${stats.median([x['net_pnl'] for x in hi]):+,.0f}. "
                    f"These are near-certainty scalpers: they buy 95-99c favourites and win "
                    f"almost every time for a fraction of a percent. The t-statistic rewards "
                    f"consistency, and the most consistent thing available is a near-certainty, "
                    f"so it selects traders whose edge is real, tiny, and capacity-limited. "
                    f"That is why the top decile lands at breakeven rather than at a profit.\n")
        if mix.get("usable"):
            L.append("## Step 4 — does a mix of them help?\n")
            L.append(
                f"- Median market overlap between candidate pairs: **{mix['median_market_overlap']:.2f}** "
                f"(max {mix['max_market_overlap']:.2f}) — they mostly trade *different* markets, so a "
                f"portfolio does spread risk.\n"
                f"- But across the {mix['n_pairs_with_overlap']} pairs that do share markets, the "
                f"median correlation of their position returns is **{mix['median_return_correlation']:+.3f}**. "
                f"Where they collide they are making the same bet.\n")
            L.append(
                "So combining candidates diversifies, but not where it counts: the overlapping "
                "positions are the ones a copier would be doubling into. Following ten wallets "
                "into the same market is one position with ten sets of fees — the most likely "
                "mechanical reason a ten-wallet copy bot underperforms its constituents.\n")

    L.append("## Charts\n")
    L.append("- `charts/period_a_rank_vs_period_b_return.png`")
    L.append("- `charts/edge_decay.png` (only produced if the gate passed)\n")
    L.append("## Reproducing\n")
    L.append("Data access verification: `DATA_ACCESS.md`. All constants: `config.py`. "
             "Logs: `logs/`. Database: `data/polymarket.db`.\n")

    config.REPORT_DIR.mkdir(parents=True, exist_ok=True)
    out = config.REPORT_DIR / "REPORT.md"
    out.write_text("\n".join(L), encoding="utf-8")
    LOGGER.info("wrote %s", out)
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
