"""The README's chart: cumulative realised P&L of the paper forward test, three
ways -- as booked at the copied wallet's price, after the slippage measured on
the order book at the moment of copying, and after estimated taker fees, which
the paper ledger does not charge. Drawn for light and dark mode.

    python docs/make_readme_chart.py --db papertrader/data/pt/paper.db
"""

import argparse
import datetime as dt
import sqlite3
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.ticker import FuncFormatter  # noqa: E402

FEE_RATE = 0.019   # taker fees measured on the followed Dota wallet's markets, Aug-Sep 2026
OUTAGE = (dt.datetime(2026, 11, 2, 22, 28), dt.datetime(2026, 11, 6, 16, 18))
THEMES = {
    "light": {"surface": "#ffffff", "text": "#191919", "muted": "#666666", "grid": "#e6e6e6",
              "band": "#f0f0f0", "series": ["#257de0", "#f47230", "#00b894"]},
    "dark": {"surface": "#191919", "text": "#efefef", "muted": "#9c9c9c", "grid": "#333333",
             "band": "#262626", "series": ["#338ced", "#e76624", "#00a888"]},
}


def series(db):
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    rows = con.execute("""SELECT closed_ts, final_pnl, COALESCE(real_final_pnl, final_pnl), COALESCE(cost_basis, 0)
                          FROM positions WHERE final_pnl IS NOT NULL ORDER BY closed_ts""").fetchall()
    t, a, b, c = [], [], [], []
    x = y = z = 0.0
    for ts, booked, slip, cost in rows:
        x += booked
        y += slip
        z += slip - FEE_RATE * cost
        t.append(dt.datetime.fromtimestamp(ts, dt.timezone.utc).replace(tzinfo=None))
        a.append(x)
        b.append(y)
        c.append(z)
    return t, [a, b, c]


def draw(t, ys, theme, out):
    th = THEMES[theme]
    plt.rcParams.update({"font.size": 10, "axes.edgecolor": th["grid"], "text.color": th["text"],
                         "axes.labelcolor": th["muted"], "xtick.color": th["muted"], "ytick.color": th["muted"]})
    fig, ax = plt.subplots(figsize=(10, 5.4), dpi=160)
    fig.patch.set_facecolor(th["surface"])
    ax.set_facecolor(th["surface"])
    ax.axvspan(*OUTAGE, color=th["band"], zorder=0, lw=0)
    ax.text(OUTAGE[0] + (OUTAGE[1] - OUTAGE[0]) / 2, 0.97, "data API\noutage", transform=ax.get_xaxis_transform(),
            ha="center", va="top", fontsize=8, color=th["muted"])
    names = ["Booked at their fill price", "After measured slippage", "After slippage and est. fees"]
    for y, name, color in zip(ys, names, th["series"]):
        ax.plot(t, y, drawstyle="steps-post", lw=2, color=color, label=name, solid_capstyle="round")
        ax.plot([t[-1]], [y[-1]], "o", ms=5, color=color, mec=th["surface"], mew=1.5, zorder=5)
    ends = [y[-1] for y in ys]
    pos = sorted(range(3), key=lambda i: -ends[i])
    gap = (max(max(y) for y in ys) - min(0, min(min(y) for y in ys))) * 0.075
    placed = []
    xlab = t[-1] + (t[-1] - t[0]) * 0.012
    for i in pos:
        v = ends[i]
        while any(abs(v - p) < gap for p in placed):
            v -= gap / 3
        placed.append(v)
        ax.annotate(f"{'+' if ends[i] >= 0 else '-'}${abs(ends[i]):,.0f}", (t[-1], ends[i]), xytext=(xlab, v),
                    fontsize=9, color=th["text"], va="center", ha="left", annotation_clip=False)
    ax.axhline(0, color=th["muted"], lw=0.8, zorder=1)
    ax.grid(axis="y", color=th["grid"], lw=0.8)
    ax.grid(axis="x", visible=False)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(th["grid"])
    ax.tick_params(length=0)
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{'-' if v < 0 else ''}${abs(v) / 1000:,.0f}k" if v else "$0"))
    ax.xaxis.set_major_locator(mdates.MonthLocator())
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %Y"))
    ax.set_xlim(t[0], t[-1] + (t[-1] - t[0]) * 0.09)
    leg = ax.legend(loc="upper left", frameon=False, fontsize=9, labelcolor=th["text"], handlelength=1.6)
    leg.set_zorder(6)
    fig.text(0.06, 0.955, "Paper forward test: cumulative realised P&L, $10,000 bankroll",
             fontsize=13, fontweight="bold", color=th["text"], ha="left")
    fig.text(0.06, 0.912, f"{t[0]:%b} {t[0].day} - {t[-1]:%b} {t[-1].day}, {t[-1].year}, {len(t):,} settled positions. "
             f"93% of the stake followed one wallet. No real orders were placed.",
             fontsize=9, color=th["muted"], ha="left")
    fig.subplots_adjust(left=0.06, right=0.9, top=0.86, bottom=0.08)
    fig.savefig(out, facecolor=th["surface"])
    plt.close(fig)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="papertrader/data/pt/paper.db")
    a = ap.parse_args()
    t, ys = series(a.db)
    here = Path(__file__).parent
    for theme in THEMES:
        draw(t, ys, theme, here / f"live_pnl_{theme}.png")
    print(f"{len(t)} settled; ends: booked {ys[0][-1]:+,.0f}, after slippage {ys[1][-1]:+,.0f}, "
          f"after est. fees {ys[2][-1]:+,.0f}")


if __name__ == "__main__":
    main()
