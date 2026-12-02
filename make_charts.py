"""Charts: period A rank vs period B return, and edge decay curves."""

import json
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

import config
from pmlib import db, log, stats

LOGGER = log.get("charts")

FG = "#1b1b1f"
ACCENT = "#c8102e"
GRID = "#d8d8dc"


def _style(ax):
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_color(GRID)
    ax.spines["bottom"].set_color(GRID)
    ax.grid(True, color=GRID, linewidth=0.6, alpha=0.6)
    ax.set_axisbelow(True)


def chart_rank_vs_return(gate, path):
    res = None
    for r in gate["all"]["results"]:
        if r.get("usable") and r["metric"] == "cap_weighted_ret":
            res = r
            break
    if not res or not res.get("scatter"):
        LOGGER.warning("no usable scatter for rank chart")
        return False

    pts = res["scatter"]
    n = len(pts)
    ranks = np.arange(1, n + 1)
    yb = np.array([p[1] for p in pts], dtype=float)

    fig, ax = plt.subplots(figsize=(10, 6), dpi=140)
    ax.scatter(ranks, yb, s=9, alpha=0.28, color=FG, linewidths=0, label="wallet")

    # decile means: the visual form of the actual test
    nb = 10
    edges = np.linspace(0, n, nb + 1).astype(int)
    xs, ms, los, his = [], [], [], []
    for i in range(nb):
        seg = yb[edges[i]:edges[i + 1]]
        if len(seg) < 2:
            continue
        xs.append((edges[i] + edges[i + 1]) / 2)
        ms.append(seg.mean())
        se = seg.std(ddof=1) / np.sqrt(len(seg))
        los.append(seg.mean() - 1.96 * se)
        his.append(seg.mean() + 1.96 * se)
    ax.plot(xs, ms, color=ACCENT, lw=2.2, marker="o", ms=5, label="decile mean ±95% CI", zorder=5)
    ax.fill_between(xs, los, his, color=ACCENT, alpha=0.16, zorder=4)

    pop = float(np.mean(yb))
    ax.axhline(pop, color="#3b6ea5", lw=1.4, ls="--",
               label=f"population mean ({pop:+.3f})", zorder=3)
    ax.axhline(0, color=GRID, lw=1)

    rho = res["spearman_rho"]
    pv = res["spearman_p"]
    ax.set_xlabel("period A rank by capital-weighted return  (1 = best in the V1 era)")
    ax.set_ylabel("period B capital-weighted return (V2 era)")
    ax.set_title(
        f"Does period A skill predict period B?   Spearman ρ = {rho:+.4f}  "
        f"(p = {pv:.3f}, n = {n})",
        color=FG, fontsize=12.5, pad=14,
    )
    lo_q, hi_q = np.percentile(yb, [1, 99])
    pad = 0.12 * (hi_q - lo_q + 1e-9)
    ax.set_ylim(lo_q - pad, hi_q + pad)
    ax.legend(frameon=False, fontsize=9)
    _style(ax)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)
    LOGGER.info("wrote %s", path)
    return True


def chart_decay(con, path):
    rows = con.execute(
        """SELECT lag_s, COUNT(*) n, SUM(observable) obs FROM edge_decay
           GROUP BY lag_s ORDER BY lag_s"""
    ).fetchall()
    if not rows:
        LOGGER.info("no edge decay data (expected if the gate did not pass)")
        return False

    # Retention, not raw price move: the edge still available at +lag as a share
    # of the edge at the candidate's own fill, scored against actual resolution.
    # Raw price move is dominated by noise at these horizons and reads as a
    # meaningless squiggle around zero.
    tok = {r["token_id"]: (r["condition_id"], r["outcome_index"])
           for r in con.execute("SELECT token_id,condition_id,outcome_index FROM tokens")}
    mkres = {r["condition_id"]: r["resolved_index"]
             for r in con.execute("SELECT condition_id,resolved_index FROM markets WHERE resolution_clean=1")}
    lags, retained, med_ret, cover = [], [], [], []
    for r in rows:
        lag = r["lag_s"]
        d = con.execute(
            """SELECT token_id, fill_price, px_at_lag, side FROM edge_decay
               WHERE lag_s=? AND observable=1""", (lag,)).fetchall()
        rets = []
        for x in d:
            t = tok.get(x["token_id"])
            if not t:
                continue
            ri = mkres.get(t[0])
            if ri is None:
                continue
            payout = 1.0 if t[1] == ri else 0.0
            fp, pl = x["fill_price"], x["px_at_lag"]
            ef = (payout - fp) if x["side"] == "BUY" else (fp - payout)
            el = (payout - pl) if x["side"] == "BUY" else (pl - payout)
            if abs(ef) > 1e-6:
                rets.append(el / ef)
        if not rets:
            continue
        lags.append(lag)
        retained.append(100.0 * float(np.mean(rets)))
        med_ret.append(100.0 * float(np.median(rets)))
        cover.append(100.0 * (r["obs"] or 0) / max(r["n"], 1))

    if not lags:
        return False
    fig, (ax, ax2) = plt.subplots(2, 1, figsize=(9, 7), dpi=140, sharex=True,
                                  gridspec_kw={"height_ratios": [2.2, 1]})
    ax.plot(range(len(lags)), retained, color=ACCENT, lw=2.2, marker="o", ms=6, label="mean")
    ax.plot(range(len(lags)), med_ret, color="#3b6ea5", lw=2.0, marker="s", ms=5,
            ls="--", label="median")
    ax.axhline(100, color=GRID, lw=1.2)
    ax.set_ylabel("% of the candidate's edge still available")
    ax.set_ylim(0, 130)
    ax.legend(frameon=False, fontsize=9)
    ax.set_title("Edge decay after the candidate's fill  (100% = entering at their price)",
                 color=FG, fontsize=12.5, pad=12)
    _style(ax)

    ax2.bar(range(len(lags)), cover, color="#3b6ea5", alpha=0.8, width=0.55)
    ax2.set_ylabel("% of fills\nobservable")
    ax2.set_ylim(0, 100)
    ax2.set_xticks(range(len(lags)))
    ax2.set_xticklabels([f"+{l}s" if l < 60 else f"+{l // 60}m" for l in lags])
    ax2.set_xlabel("lag after fill")
    _style(ax2)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)
    LOGGER.info("wrote %s", path)
    return True


def main():
    con = db.init()
    config.CHART_DIR.mkdir(parents=True, exist_ok=True)
    p = config.REPORT_DIR / "gate_result.json"
    if p.exists():
        gate = json.load(open(p))
        chart_rank_vs_return(gate, config.CHART_DIR / "period_a_rank_vs_period_b_return.png")
    else:
        LOGGER.error("no gate_result.json; run run_gate.py first")
    chart_decay(con, config.CHART_DIR / "edge_decay.png")
    con.close()


if __name__ == "__main__":
    sys.exit(main())
