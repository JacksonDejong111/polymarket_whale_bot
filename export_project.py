"""Everything this project knows, as one Excel workbook and a folder of CSVs.

The research database is 22 GB (16 million fills), so it is exported in two
ways: in full for every wallet that matters to a decision -- the ten followed,
every wallet ever followed, and the top 60 the next re-rank would scan -- and as
monthly summaries for the rest. The live paper ledger, the settings in effect,
the wallet lists, and every results table in STRATEGY.md go in whole.

    python export_project.py --live papertrader/data/pt

--live is a folder unpacked from the server bundle (paper.db, wallets.json,
skip_competitions.json, env.txt). Output lands in exports/.
"""

import argparse
import datetime as dt
import importlib.util
import json
import re
import shutil
import sqlite3
import sys
import zipfile
from pathlib import Path

import pandas as pd
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

import config
import sweep_common as sc

ROOT = Path(__file__).parent
BOT = ROOT / "papertrader"
SCAN = 60
LOOKBACK = 180
UTC = dt.timezone.utc
HEADER_FILL = PatternFill("solid", fgColor="1F3864")
HEADER_FONT = Font(name="Arial", bold=True, color="FFFFFF", size=10)
BOLD = Font(name="Arial", bold=True, size=10)
MONEY = '$#,##0.00;-$#,##0.00;"-"'
PCT = "0.0%"
PRICE = "0.000"
WHEN = "yyyy-mm-dd hh:mm"


def ts(v):
    if v is None or (isinstance(v, float) and v != v):
        return None
    try:
        return dt.datetime.fromtimestamp(int(v), UTC).replace(tzinfo=None)
    except (TypeError, ValueError, OSError):
        return None


def comp(slug):
    return str(slug or "?").split("-")[0].lower()


def frame(con, sql, args=()):
    return pd.read_sql_query(sql, con, params=list(args))


def to_times(df, cols):
    for c in cols:
        if c in df:
            df[c] = df[c].map(ts)
    return df


# ------------------------------------------------------------------ settings

def bot_config(live):
    """The bot's settings as the server runs them: the server's .env applied over
    the code defaults, each with the comment that explains it in config.py."""
    import os
    over = {}
    env = live / "env.txt"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                if "TOKEN" in k or "CHAT_ID" in k:
                    continue
                over[k.strip()] = v.strip()
                os.environ[k.strip()] = v.strip()
    spec = importlib.util.spec_from_file_location("ptconfig", BOT / "config.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    rows = _documented(BOT / "config.py", mod, "paper bot (papertrader/config.py)", over)
    rows += _documented(ROOT / "config.py", config, "research (config.py)", {})
    return pd.DataFrame(rows)


def _documented(path, mod, scope, over):
    rows, note = [], []
    for line in path.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if s.startswith("#"):
            text = s.lstrip("#").strip()
            divider = "---" in text and len(re.sub(r"[-=\s]", "", text)) <= 30
            if text and not divider:
                note.append(text)
            continue
        m = re.match(r"^([A-Z][A-Z0-9_]*)\s*=", line)
        if m:
            name = m.group(1)
            if "TOKEN" in name or "CHAT_ID" in name or not hasattr(mod, name):
                note = []
                continue
            v = getattr(mod, name)
            if isinstance(v, (set, frozenset)):
                v = ", ".join(sorted(map(str, v)))
            elif isinstance(v, (list, tuple, dict)):
                v = json.dumps(v, default=str)[:500]
            elif isinstance(v, Path):
                v = str(v.relative_to(path.parent)) if path.parent in v.parents else v.name
            inline = line.split("#", 1)[1].strip() if "#" in line.split("=", 1)[1] else ""
            rows.append({"scope": scope, "setting": name, "value_in_effect": str(v),
                         "source": "server .env" if name in over else "code default",
                         "explanation": " ".join(note + ([inline] if inline else []))[:1500]})
        if not s.startswith("#"):
            note = []
    return rows


# ------------------------------------------------------------------ research

def research(live_wallets, followed, ever):
    con = sc.connect()
    bad = sc.banned(con)
    t = config.WINDOW_END_TS
    lo = t - LOOKBACK * sc.DAY
    order = sc.ranked(con, lo, t, bad, known_by=t)
    rank = {w: i + 1 for i, w in enumerate(order)}
    wallets = sorted(set(order[:SCAN]) | set(followed) | set(ever) | set(live_wallets))
    q = ",".join("?" * len(wallets))

    pos = frame(con, f"""
        SELECT p.wallet, p.period, p.condition_id, p.token_id, t.outcome, m.slug, m.question,
               k.kind AS market_kind, m.category, m.end_date AS market_end_date,
               p.n_fills, p.shares_bought, p.shares_sold, p.net_shares, p.entry_price, p.exit_price,
               p.capital_at_risk, p.gross_pnl, p.fees_paid, p.net_pnl, p.return_per_dollar,
               p.first_ts, p.last_ts, p.resolution_ts, p.holding_period_s, p.resolved,
               m.fee_type, m.fee_rate, m.volume AS market_volume
        FROM positions p
        LEFT JOIN markets m ON m.condition_id=p.condition_id
        LEFT JOIN market_kind k ON k.condition_id=p.condition_id
        LEFT JOIN tokens t ON t.token_id=p.token_id
        WHERE p.wallet IN ({q}) ORDER BY p.wallet, p.first_ts""", wallets)
    pos.insert(1, "rank_180d_at_2026_09_09", pos["wallet"].map(rank))
    pos.insert(2, "followed_now", pos["wallet"].isin(followed))
    pos["competition"] = pos["slug"].map(comp)
    pos["copyable"] = ((pos["market_kind"] == "moneyline") & pos["entry_price"].between(sc.LO, sc.HI)
                       & (pos["capital_at_risk"] >= sc.MIN_STAKE))
    pos["holding_days"] = pos["holding_period_s"] / 86400.0
    pos["in_ranking_window"] = (pos["first_ts"] >= lo) & (pos["first_ts"] < t)
    pos = to_times(pos, ["first_ts", "last_ts", "resolution_ts"]).drop(columns=["holding_period_s"])

    stats = pos[pos["in_ranking_window"]].groupby("wallet").agg(
        positions_180d=("net_pnl", "size"), net_pnl_180d=("net_pnl", "sum"),
        capital_180d=("capital_at_risk", "sum"))
    cp = pos[pos["in_ranking_window"] & pos["copyable"]].groupby("wallet").agg(
        copyable_positions_180d=("net_pnl", "size"), copyable_pnl_180d=("net_pnl", "sum"),
        copyable_capital_180d=("capital_at_risk", "sum"), last_copyable_entry=("first_ts", "max"))
    top = pd.DataFrame({"rank": range(1, SCAN + 1), "wallet": order[:SCAN]})
    top = top.join(stats, on="wallet").join(cp, on="wallet")
    top["copyable_share_of_pnl"] = top["copyable_pnl_180d"] / top["net_pnl_180d"]
    top["followed_now"] = top["wallet"].isin(followed)
    top["ever_followed"] = top["wallet"].isin(set(ever) | set(followed))

    metrics = frame(con, """
        SELECT m.*, w.discovery_src, w.first_seen_ts, w.last_seen_ts, w.n_fills_api, w.api_capped,
               w.onchain_backfilled, w.maker_pct AS wallet_maker_pct, w.maker_pct_lo, w.maker_pct_hi,
               v.n_pos AS visibility_positions, v.invisible_pct
        FROM wallet_metrics m LEFT JOIN wallets w ON w.wallet=m.wallet
        LEFT JOIN wallet_visibility v ON v.wallet=m.wallet ORDER BY m.net_pnl DESC""")
    metrics.insert(1, "rank_180d_at_2026_09_09", metrics["wallet"].map(rank))
    metrics.insert(2, "excluded_from_ranking", metrics["wallet"].isin(bad))
    metrics = to_times(metrics, ["first_seen_ts", "last_seen_ts"])

    month = "strftime('%Y-%m', {c}, 'unixepoch')"
    by_month = frame(con, f"""
        SELECT {month.format(c='first_ts')} AS month, COUNT(*) AS positions,
               COUNT(DISTINCT wallet) AS wallets, SUM(resolved) AS resolved_positions,
               SUM(capital_at_risk) AS capital_at_risk, SUM(net_pnl) AS net_pnl,
               SUM(fees_paid) AS fees_paid FROM positions GROUP BY month ORDER BY month""")
    # Fills carry no reliable maker flag or fee (both were measured elsewhere:
    # maker share by chain sampling, fees per position), so only counts and
    # notional are taken from them.
    fills_month = frame(con, f"""
        SELECT {month.format(c='ts')} AS month, COUNT(*) AS fills, SUM(size*price) AS notional
        FROM fills GROUP BY month ORDER BY month""")
    by_month = by_month.merge(fills_month, on="month", how="outer")

    decay = frame(con, """
        SELECT lag_s AS seconds_after_fill, COUNT(*) AS fills,
               AVG(CASE WHEN side='BUY' THEN px_at_lag - fill_price ELSE fill_price - px_at_lag END) AS mean_move_against_follower,
               AVG(observable) AS share_observable
        FROM edge_decay WHERE px_at_lag IS NOT NULL GROUP BY lag_s ORDER BY lag_s""")

    comps = pos[pos["in_ranking_window"] & pos["copyable"] & pos["followed_now"]].groupby("competition").agg(
        positions=("net_pnl", "size"), wins=("net_pnl", lambda s: int((s > 0).sum())),
        capital=("capital_at_risk", "sum"), net_pnl=("net_pnl", "sum")).reset_index()
    comps["return_per_dollar"] = comps["net_pnl"] / comps["capital"]
    comps = comps.sort_values("capital", ascending=False)
    con.close()
    return pos, top, metrics, by_month, decay, comps


# ------------------------------------------------------------------ findings

def findings():
    """Every table in STRATEGY.md, under the heading it sits beneath."""
    rows, section, n = [], "", 0
    lines = (ROOT / "STRATEGY.md").read_text(encoding="utf-8").splitlines()
    i = 0
    clean = lambda c: re.sub(r"[*`]", "", c).strip()
    while i < len(lines):
        s = lines[i].strip()
        if s.startswith("#"):
            section = s.lstrip("#").strip()
        if s.startswith("|") and i + 1 < len(lines) and re.match(r"^\|[\s:|-]+\|$", lines[i + 1].strip()):
            n += 1
            j, r = i, 0
            while j < len(lines) and lines[j].strip().startswith("|"):
                if j != i + 1:
                    cells = [clean(c) for c in lines[j].strip().strip("|").split("|")]
                    row = {"section": section, "table": n, "row": "header" if r == 0 else r}
                    row.update({f"col{k + 1}": v for k, v in enumerate(cells)})
                    rows.append(row)
                    r += 1
                j += 1
            i = j
            continue
        i += 1
    return pd.DataFrame(rows)


# ------------------------------------------------------------------ live

def live_ledger(live):
    con = sqlite3.connect(f"file:{live / 'paper.db'}?mode=ro", uri=True)
    names = dict(con.execute("SELECT wallet, name FROM wallet_names").fetchall())
    slug = dict(con.execute("SELECT condition_id, slug FROM markets").fetchall())
    followed = json.loads((live / "wallets.json").read_text())

    pos = frame(con, "SELECT * FROM positions ORDER BY opened_ts")
    pos.insert(1, "name", pos["wallet"].map(names))
    pos.insert(2, "followed_now", pos["wallet"].isin(followed))
    pos["competition"] = pos["condition_id"].map(lambda c: comp(slug.get(c)))
    pos["pnl_after_slippage"] = pos["real_final_pnl"].where(pos["real_final_pnl"].notna(), pos["final_pnl"])
    pos["return_per_dollar"] = pos["final_pnl"] / pos["cost_basis"].where(pos["cost_basis"] > 0.01)
    pos = to_times(pos, ["opened_ts", "last_ts", "closed_ts", "their_seen_ts", "mark_ts"])

    fills = frame(con, "SELECT * FROM fills ORDER BY ts")
    fills.insert(1, "name", fills["wallet"].map(names))
    fills["seconds_late_when_seen"] = fills["created"] - fills["ts"]
    fills["competition"] = fills["condition_id"].map(lambda c: comp(slug.get(c)))
    fills = to_times(fills, ["ts", "created", "quote_ts"])

    shadow = frame(con, "SELECT * FROM shadow ORDER BY opened_ts")
    shadow.insert(1, "name", shadow["wallet"].map(names))
    shadow = to_times(shadow, ["opened_ts", "resolved_ts", "settled_ts"])
    markets = to_times(frame(con, "SELECT * FROM markets"), ["resolution_ts", "checked_ts"])
    # A failing feed logs the same error on every poll -- the v1 retirement wrote
    # about 100,000 identical rows -- so repeats collapse to one row with their
    # first and last time and a count. Starts and stops are kept one by one.
    ev = frame(con, "SELECT * FROM events ORDER BY ts")
    err = ev[ev["kind"] == "error"].groupby(["kind", "detail"], dropna=False).agg(
        first_ts=("ts", "min"), last_ts=("ts", "max"), times=("id", "size")).reset_index()
    rest = ev[ev["kind"] != "error"].assign(first_ts=lambda d: d["ts"], last_ts=lambda d: d["ts"], times=1)
    events = pd.concat([err, rest[["kind", "detail", "first_ts", "last_ts", "times"]]], ignore_index=True)
    events = to_times(events.sort_values("first_ts"), ["first_ts", "last_ts"])
    events = events[["first_ts", "last_ts", "times", "kind", "detail"]]
    reports = frame(con, "SELECT * FROM reports ORDER BY day")
    reports["body"] = reports["body"].map(lambda b: re.sub(r"<[^>]+>", "", str(b or "")).replace("&amp;", "&"))
    reports = to_times(reports, ["sent_ts"])
    last = con.execute("SELECT MAX(created) FROM fills").fetchone()[0]
    con.close()
    return pos, fills, shadow, markets, events, reports, names, followed, ts(last)


def wallet_lists(live, names):
    rows = []
    for f in sorted((BOT / "wallets_history").glob("*.json")) + [live / "wallets.json"]:
        stamp = re.search(r"(\d{8})", f.name)
        when = stamp.group(1) if stamp else "current (server)"
        for i, w in enumerate(json.loads(f.read_text())):
            rows.append({"list": when, "source_file": f.name, "position": i + 1, "wallet": w,
                         "name": names.get(w)})
    return pd.DataFrame(rows)


TIMELINE = [
    ("2025-09-08", "Research window opens", "One year of Polymarket fills (API plus on-chain backfill) begins."),
    ("2026-09-08", "Research window closes", "16.0M fills, 8.4M positions, 2.78M markets, 5,998 wallets studied."),
    ("2026-09-10", "Paper bot live on the VPS", "First paper fills recorded; 61-day ranking, $500 cap."),
    ("2026-09-14", "Ranking leak corrected", "Rankings restricted to outcomes settled at ranking time, six schedule "
     "phases; 180-day lookback adopted; new list of 10 applied."),
    ("2026-09-15", "Rules deployed", "Losing-streak bench, competition skip list, 7-day settle window, $1,000 cap, "
     "parallel polling, CLOB-based resolution fix, dropped wallets reconciled."),
    ("2026-09-17", "Bench tie-break fixed", "Two sides of one market settling together no longer bench a wallet."),
    ("2026-09-29", "Live checks", "Feed lag shown to be the data API; POLL_SECONDS found stuck at 60 by .env; "
     "flat $5 sizing tested on the ledger (breakeven after slippage)."),
    ("2026-10-22", "Check-in", "Bench kept (research: skipped bets lost 8.7%/$); 10 wallets, no activity check "
     "confirmed; re-rank maker screen disabled; drawdown reading shows current fall."),
    ("2026-10-27", "Real-money review", "Taker fees (~1.9% of stake on Dota) not charged by the paper ledger; "
     "one week supplied most of the profit."),
    ("2026-11-02", "Data API v1 retired", "Every data API call answered 410; the bot saw no fills."),
    ("2026-11-06", "Ported to Data API v2", "Taker-only feed verified on chain; fills seen over 30 minutes late are "
     "recorded but never copied."),
    ("2026-11-14", "Re-rank due", "Scheduled 61-day re-rank; not reflected in this export unless the live "
     "snapshot postdates it."),
]


def readme(sheets, live_until):
    r = lambda sec, item, det: {"section": sec, "item": item, "detail": det}
    rows = [
        r("Project", "What it is", "A research engine and paper-trading monitor for copying profitable Polymarket "
          "wallets. Analysis only: no order is ever placed. Built for a US resident, who cannot trade on global "
          "Polymarket."),
        r("Project", "Data freshness", f"Research data: 2025-09-08 to 2026-09-08. Live paper ledger: through "
          f"{live_until:%Y-%m-%d %H:%M} UTC (the latest server snapshot on this machine). "
          f"Exported {dt.datetime.now(UTC):%Y-%m-%d %H:%M} UTC."),
        r("Project", "Times", "Every timestamp is UTC."),
        r("Who is followed", "1. Universe", "Wallets discovered by sampling markets, minus market-maker-like wallets "
          "(two-sided or high-volume grinders) and wallets whose activity the API under-reports."),
        r("Who is followed", "2. Ranking", "Net P&L over the trailing 180 days, counting only outcomes already "
          "settled at the moment of ranking, at least 20 such positions."),
        r("Who is followed", "3. Selection", "Top 10. No activity check, no maker-share screen: both tested worse "
          "(see Research findings)."),
        r("Who is followed", "4. Re-rank", "Every 61 days (papertrader/rebalance.py)."),
        r("What gets copied", "Order of checks", "A followed wallet's taker fill is seen -> entry price 0.30-0.90 -> "
          "their stake at least $50 -> not a prop market -> a sell needs a mirrored position -> seen within 30 "
          "minutes of the fill -> competition not on the skip list -> wallet not benched (2 straight losses) -> "
          "market settles within 7 days -> sized at 3% of their stake, capped at $1,000 -> capped per token -> "
          "book quoted to measure slippage."),
        r("What gets copied", "Exits", "Their sells are mirrored proportionally; reconciliation against their live "
          "holdings closes positions they left without a visible sell; markets settle from the CLOB."),
        r("Stop rules", "Thresholds", "Return per dollar over 61 days below -5%; drawdown over 15% of bankroll; "
          "share shortfall from slippage over 8%; one wallet over 60% of stake. Reported nightly; deciding is "
          "manual."),
        r("Evidence", "Recommended configuration", "10 wallets, 180-day lookback, both skip rules, 7-day window: "
          "15.68% per dollar per 61 days on their capital, worst phase 13.07%, 7.75% with each fold's best "
          "wallet removed; +$2,723 per 61 days at bot sizing after 4.7% slippage, worst fold -$2,625."),
        r("Caveats", "Taker fills only", "The data API shows only fills where a wallet crossed the spread; 76% of "
          "the followed wallets' fills are resting-order fills nobody can copy. Research and bot both see the "
          "taker side only."),
        r("Caveats", "Fees", "The paper ledger charges no fees. Dota markets carried taker fees of about 1.9% of "
          "stake in Aug-Sep 2026 (research data), so paper P&L overstates."),
        r("Caveats", "Concentration", "One Dota wallet (0xf3ce7f04...) supplied 85-92% of the live stake."),
        r("Caveats", "Venue", "The US venue did not list esports when last checked; the wallet producing most "
          "live profit may not be tradeable for a US resident."),
        r("Caveats", "Gap", "2026-11-02 to 2026-11-06: no fills seen (data API v1 retired). Fills from the gap are "
          "recorded but never copied."),
        r("Caveats", "Scope of research export", "Research positions are exported in full for 61 wallets: the ten "
          "followed, every wallet ever followed, and the top 60 of the 180-day ranking. The other ~5,900 wallets "
          "appear in Research wallets (one row per wallet and half-year) and Research by month."),
    ]
    for name, (desc, n) in sheets.items():
        rows.append(r("Sheet guide", name, f"{desc} ({n:,} rows)"))
    return pd.DataFrame(rows)


# ------------------------------------------------------------------ writing

def style(ws, df, money=(), pct=(), price=(), wide=()):
    ws.freeze_panes = "A2"
    if ws.max_row > 1:
        ws.auto_filter.ref = ws.dimensions
    for c in ws[1]:
        c.font, c.fill = HEADER_FONT, HEADER_FILL
        c.alignment = Alignment(wrap_text=True, vertical="top")
    sample = df.head(300)
    for i, col in enumerate(df.columns, 1):
        letter = get_column_letter(i)
        if col in wide:
            width = 90
        else:
            vals = sample[col].astype(str).str.len() if len(sample) else pd.Series([0])
            width = min(45, max(len(str(col)) * 0.9, float(vals.quantile(0.9)) if len(vals) else 8) + 2)
        ws.column_dimensions[letter].width = max(8, width)
        fmt = (MONEY if col in money else PCT if col in pct else PRICE if col in price
               else WHEN if pd.api.types.is_datetime64_any_dtype(df[col]) else None)
        wrap = col in wide
        if fmt or wrap:
            for (cell,) in ws.iter_rows(min_row=2, min_col=i, max_col=i):
                if fmt:
                    cell.number_format = fmt
                if wrap:
                    cell.alignment = Alignment(wrap_text=True, vertical="top")


def summary_sheet(wb, pos, sheet="Live positions"):
    """Per-wallet live totals as formulas over the Live positions sheet, so they
    stay right if rows there are edited or filtered out."""
    ws = wb.create_sheet("Live summary", 1)
    col = {c: get_column_letter(i + 1) for i, c in enumerate(pos.columns)}
    n = len(pos) + 1
    rng = lambda c: f"'{sheet}'!${col[c]}$2:${col[c]}${n}"
    head = ["wallet", "name", "followed now", "positions", "settled", "won", "staked ($)",
            "booked P&L ($)", "P&L after slippage ($)", "return per $ (after slippage)", "win rate"]
    ws.append(head)
    wallets = (pos.groupby(["wallet"]).agg(name=("name", "first"), followed=("followed_now", "first"),
                                           staked=("cost_basis", "sum"))
               .sort_values("staked", ascending=False).reset_index())
    for i, w in enumerate(wallets.itertuples(), start=2):
        ws.append([w.wallet, w.name or "", "yes" if w.followed else "",
                   f"=COUNTIFS({rng('wallet')},A{i})",
                   f'=COUNTIFS({rng("wallet")},A{i},{rng("status")},"<>open")',
                   f'=COUNTIFS({rng("wallet")},A{i},{rng("final_pnl")},">0")',
                   f"=SUMIFS({rng('cost_basis')},{rng('wallet')},A{i})",
                   f"=SUMIFS({rng('final_pnl')},{rng('wallet')},A{i})",
                   f"=SUMIFS({rng('pnl_after_slippage')},{rng('wallet')},A{i})",
                   f"=IFERROR(I{i}/G{i},0)", f"=IFERROR(F{i}/E{i},0)"])
    last = ws.max_row
    t = last + 1
    ws.append(["TOTAL", "", "", f"=SUM(D2:D{last})", f"=SUM(E2:E{last})", f"=SUM(F2:F{last})",
               f"=SUM(G2:G{last})", f"=SUM(H2:H{last})", f"=SUM(I2:I{last})",
               f"=IFERROR(I{t}/G{t},0)", f"=IFERROR(F{t}/E{t},0)"])
    ws.append([])
    ws.append(["Notes: computed by formula from the Live positions sheet. Staked is total capital committed "
               "(cost basis), recycled many times, not bankroll. Booked P&L assumes their fill price; after "
               "slippage uses the book measured when the bot copied. Fees are not charged in either."])
    for c in ws[1]:
        c.font, c.fill = HEADER_FONT, HEADER_FILL
        c.alignment = Alignment(wrap_text=True, vertical="top")
    for c in ws[t]:
        c.font = BOLD
    for r in range(2, t + 1):
        for c in "GHI":
            ws[f"{c}{r}"].number_format = MONEY
        for c in "JK":
            ws[f"{c}{r}"].number_format = PCT
    widths = [46, 20, 12, 11, 10, 8, 14, 15, 20, 16, 10]
    for i, wdt in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = wdt
    ws.freeze_panes = "A2"
    wb.calculation.fullCalcOnLoad = True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", default=str(BOT / "data" / "pt"))
    ap.add_argument("--out", default=str(ROOT / "exports"))
    a = ap.parse_args()
    live, out = Path(a.live), Path(a.out)

    print("live ledger ...")
    lpos, lfills, shadow, markets, events, reports, names, followed, live_until = live_ledger(live)
    lists = wallet_lists(live, names)
    ever = set(lists["wallet"])
    print("research database (ranking takes about two minutes) ...")
    rpos, top, metrics, by_month, decay, comps = research(set(lpos["wallet"]), followed, ever)
    rpos.insert(1, "name", rpos["wallet"].map(names))
    top.insert(2, "name", top["wallet"].map(names))
    skip = json.loads((live / "skip_competitions.json").read_text()).get("skip", {})
    comps["on_skip_list"] = comps["competition"].isin(skip)

    fol = pd.DataFrame({"position": range(1, len(followed) + 1), "wallet": followed})
    fol["name"] = fol["wallet"].map(names)
    fol = fol.merge(top.drop(columns=["name", "followed_now"]), on="wallet", how="left")
    live_stats = lfills.groupby("wallet").agg(live_fills_seen=("seen_key", "size"), live_fills_copied=("copied", "sum"),
                                              live_last_fill=("ts", "max"))
    live_pos = lpos.groupby("wallet").agg(live_positions=("id", "size"), live_staked=("cost_basis", "sum"),
                                          live_booked_pnl=("final_pnl", "sum"),
                                          live_pnl_after_slippage=("pnl_after_slippage", "sum"))
    fol = fol.join(live_stats, on="wallet").join(live_pos, on="wallet")

    settings = bot_config(live)
    found = findings()
    last_rerank = str(json.loads((live / "skip_competitions.json").read_text()).get("generated", "?"))[:10]
    tl = pd.DataFrame(TIMELINE, columns=["date", "event", "detail"])
    tl.loc[tl["date"] == "2026-11-14", "detail"] = (
        f"Scheduled 61-day re-rank. Last re-rank on record in the server snapshot: {last_rerank} "
        f"(date of the competition skip list it writes).")

    sheets = {
        "Live summary": ("Per-wallet live totals, by formula over Live positions", len(lpos["wallet"].unique())),
        "Settings": ("Every setting the bot and research use, value in effect and why", len(settings)),
        "Followed wallets": ("The current list with research and live statistics", len(fol)),
        "Wallet lists": ("Every list ever followed", len(lists)),
        "Ranking top 60": ("180-day ranking at the end of the research data, as the next re-rank scans it", len(top)),
        "Live positions": ("Every paper position", len(lpos)),
        "Live fills": ("Every fill the bot saw, copied or not, with the reason and the book quote", len(lfills)),
        "Live bench shadow": ("Every position the losing-streak bench tracked, copied or not", len(shadow)),
        "Live markets": ("Markets the bot looked up", len(markets)),
        "Live events": ("Starts and stops; repeated errors collapsed to one row with a count", len(events)),
        "Live daily reports": ("The nightly Telegram report text", len(reports)),
        "Research findings": ("Every results table in STRATEGY.md, under its heading", len(found)),
        "Research positions": ("Every research position of 61 decision-relevant wallets", len(rpos)),
        "Research wallets": ("Every wallet studied: metrics per half-year", len(metrics)),
        "Research by month": ("The whole research dataset by month", len(by_month)),
        "Competitions": ("Followed wallets' copyable bets by competition over the ranking window", len(comps)),
        "Price after fills": ("How far price moved against a follower 5s-10min after a fill", len(decay)),
        "Timeline": ("Project milestones", len(tl)),
    }
    data = [
        ("Read me", readme(sheets, live_until), {"wide": ("detail",)}),
        ("Settings", settings, {"wide": ("explanation",)}),
        ("Followed wallets", fol, {"money": ("net_pnl_180d", "capital_180d", "copyable_pnl_180d",
                                             "copyable_capital_180d", "live_staked", "live_booked_pnl",
                                             "live_pnl_after_slippage"), "pct": ("copyable_share_of_pnl",)}),
        ("Wallet lists", lists, {}),
        ("Ranking top 60", top, {"money": ("net_pnl_180d", "capital_180d", "copyable_pnl_180d",
                                           "copyable_capital_180d"), "pct": ("copyable_share_of_pnl",)}),
        ("Live positions", lpos, {"money": ("cost", "cost_basis", "realized_pnl", "final_pnl", "real_realized_pnl",
                                            "real_final_pnl", "pnl_after_slippage"),
                                  "price": ("entry_price", "exit_quote_price", "mark_price"),
                                  "pct": ("return_per_dollar",)}),
        ("Live fills", lfills, {"money": ("their_usd", "paper_usd", "quote_fillable"),
                                "price": ("price", "quote_price", "quote_mid", "quote_spread", "quote_vwap")}),
        ("Live bench shadow", shadow, {"money": ("cost", "proceeds", "pnl")}),
        ("Live markets", markets, {}),
        ("Live events", events, {"wide": ("detail",)}),
        ("Live daily reports", reports, {"wide": ("body",)}),
        ("Research findings", found, {}),
        ("Research positions", rpos, {"money": ("capital_at_risk", "gross_pnl", "fees_paid", "net_pnl", "market_volume"),
                                      "price": ("entry_price", "exit_price"), "pct": ("return_per_dollar",)}),
        ("Research wallets", metrics, {"money": ("capital_at_risk", "net_pnl", "gross_pnl", "fees_paid",
                                                 "pnl_sports", "pnl_politics", "pnl_crypto", "pnl_other",
                                                 "pnl_per_day", "max_drawdown")}),
        ("Research by month", by_month, {"money": ("capital_at_risk", "net_pnl", "fees_paid", "notional")}),
        ("Competitions", comps, {"money": ("capital", "net_pnl"), "pct": ("return_per_dollar",)}),
        ("Price after fills", decay, {"price": ("mean_move_against_follower",), "pct": ("share_observable",)}),
        ("Timeline", tl, {"wide": ("detail",)}),
    ]

    out.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y-%m-%d")
    xlsx = out / f"polymarket_project_{stamp}.xlsx"
    csv_dir = out / f"polymarket_project_{stamp}_csv"
    if csv_dir.exists():
        shutil.rmtree(csv_dir)
    csv_dir.mkdir()
    print("writing ...")
    with pd.ExcelWriter(xlsx, engine="openpyxl") as xw:
        xw.book._named_styles["Normal"].font = Font(name="Arial", size=10)
        for name, df, fmt in data:
            df.to_excel(xw, sheet_name=name, index=False)
            style(xw.sheets[name], df, **fmt)
            df.to_csv(csv_dir / f"{name.lower().replace(' ', '_')}.csv", index=False, encoding="utf-8-sig")
        summary_sheet(xw.book, lpos)
    with zipfile.ZipFile(out / f"polymarket_project_{stamp}_csv.zip", "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(csv_dir.glob("*.csv")):
            z.write(f, f.name)
    print(xlsx)
    return 0


if __name__ == "__main__":
    sys.exit(main())
