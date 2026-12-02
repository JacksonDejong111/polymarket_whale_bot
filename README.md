# Copying Polymarket's best traders: does the edge survive?

**A research engine and a live paper-trading test that find the Polymarket wallets
whose results persist, check whether copying them still pays after the delay,
slippage and fees a follower really faces, and run the surviving rule in real
time.** Analysis only: no order is ever placed.

## The question

Prediction markets publish every trade on-chain, so the best traders' bets are
visible to anyone. Is any of that skill *persistent* enough to copy? Which
wallets, under what rules, and does it still make money once you account for
arriving minutes late and paying the spread?

## The data

- **One year of Polymarket**, Sep 2025 to Sep 2026: 16.0 million fills,
  8.4 million rebuilt positions, 2.78 million markets and 5,998 wallets, from
  Polymarket's data API, its CLOB and Gamma APIs, and the Polygon chain.
- **A survivorship-free panel.** Wallets were found by uniform sampling of
  on-chain blocks across the year plus stratified sampling of markets, not from
  the leaderboard, so a wallet that blew up in month three is as visible as one
  still winning.
- **A live forward test** since 2026-09-10: a bot on a Linux VPS watching the
  selected wallets, copying their trades on paper, and reading the order book at
  the moment of every copy to measure what it would really have paid.
  3,943 fills seen, 700 positions settled so far.

The 22 GB research database and the live ledger are not in the repo; the
collectors that rebuild them are. Every API behaviour the pipeline relies on was
probed live and is recorded in [DATA_ACCESS.md](DATA_ACCESS.md).

## Method

1. **Rebuild positions** from fills and score them against on-chain
   resolutions. Exclude market-maker-like wallets and wallets whose activity the
   API under-reports.
2. **Walk forward.** Rank wallets on a trailing window, copy the top N for the
   next 61 days, score, roll forward, five test folds. The ranking only ever sees
   outcomes already settled at the moment it runs.
3. **Attack every result.** Six shifted re-ranking schedules, intervals that
   resample whole wallets, the return with each fold's best wallet removed, and
   placebo versions of each rule.
4. **Search the design space and keep the losers on record.** About 40
   experiments over lookback, list length, price band, stake floor, a
   losing-streak bench, competition skips, settle windows, sizing and wallet
   screens. Most ideas made things worse; [STRATEGY.md](STRATEGY.md) records
   every one with its numbers.
5. **Run what survives, live.** The paper bot copies in real time, sends Telegram
   alerts and a nightly report, measures slippage and order-book capacity, and
   checks pre-registered stop rules.

**An early headline was wrong, and the fix is part of the result.** The first
walk-forward reported 10.66% per 61 days. Two faults inflated it: the ranking
counted bets that only settled after the ranking moment, and every setting had
been tuned on the luckiest of six possible schedules. Corrected, the original
rule earns 5.78%. Figures below use the corrected method unless marked.

## Results

**Out of sample** (walk-forward, mean of six schedules; return per dollar of the
copied wallets' capital, per 61-day fold):

| configuration | return per $ | worst schedule | best wallet removed |
|---|---:|---:|---:|
| original rule: 10 wallets, 61-day ranking | 5.8% | 3.4% | |
| **final rule: 10 wallets, 180-day ranking, two skip rules, 7-day settle window** | **15.7%** | **13.1%** | **7.8%** |

At the bot's own sizing (3% of the trader's stake, capped at $1,000, on a $10,000
paper bankroll) the final rule is worth about **+$2,700 per 61 days after
slippage**, with a worst single fold of -$2,600. Findings that shaped it:

- **Their stake size is the signal.** Mirroring each trader's bet size returned
  10.7% per dollar against 0.4% for equal-sized copies (original method). The
  live ledger agrees: a flat $5 per trade broke even after slippage.
- **Dollars made predicts; consistency does not.** Twenty wallet-quality screens
  (win rate, t-statistic, steady results across sub-periods, small drawdowns,
  specialist focus, recent activity) and not one helped (original method): each
  removed exactly the lumpy, high-variance wallets that carry the return. On the
  corrected method, a market-maker screen halved it, and fifteen wallets instead
  of ten earned the same money with a deeper worst stretch.
- **A losing-streak bench helps**: skipping a wallet after two straight losses
  adds about 2.7 points. For the main live wallet, the bets it skipped lost
  8.7% per dollar.

**Live, on paper** (2026-09-10 to 2026-12-02):

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/live_pnl_dark.png">
  <img alt="Cumulative realised P&L of the paper forward test, rising from zero in September to about $11,100 booked, $10,000 after measured slippage and $7,300 after estimated fees by December 2, with a fall from mid to late November and a shaded gap for a data API outage in early November." src="docs/live_pnl_light.png">
</picture>

| measure | value |
|---|---:|
| settled positions | 700, 62.6% won |
| P&L booked at the copied trader's price | +$11,104 |
| after slippage measured on the live order book | +$10,047 |
| after estimated taker fees (1.9%, not charged by the paper ledger) | about +$7,280 |
| capital cycled through positions | $145,682 |
| deepest drawdown | -$3,902, 39% of the bankroll (Nov 14-23), recovered |
| weeks positive | 9 of 13 |
| median delay behind the copied trade | 190 s, set by the data API's publication lag |

**What the live result does and does not show.** It is positive and consistent
with the backtest per dollar. But one wallet, an esports (Dota 2) trader,
supplied 93% of the stake and all of the profit; the other nine wallets together
are at -$311. The forward test is so far a test of that trader more than of the
method, and the 39% drawdown is what that concentration costs. Esports markets
were not listed on Polymarket's US venue when last checked, so for a US resident
the profitable part is not executable.

## What I'd do next

1. **Charge fees in the ledger.** Taker fees are known per market; until the
   paper P&L includes them, it overstates by about a quarter.
2. **Re-rank and run a second fold on a list that is not one wallet**, with the
   bar set in advance: positive after fees and slippage, and still positive
   without the top wallet.
3. **Restrict the universe to markets a US resident can trade** and re-run the
   walk-forward on that alone, so ranking and scoring both see only executable
   bets.
4. **Measure the other side of the book.** 76% of the followed wallets' fills
   are resting orders a copier never sees. A recorder for the order book would
   show whether providing liquidity pays once adverse selection is counted.
5. **Refresh the data past September 2026** with the collectors ported to
   Polymarket's v2 data API, for a clean out-of-sample year.

## Stack

Python 3 (standard library HTTP, `sqlite3` and threads; pandas and matplotlib for
analysis and charts), SQLite in WAL mode, Polymarket's data (v2), CLOB and Gamma
APIs, Polygon JSON-RPC, the Telegram Bot API, systemd on an Ubuntu VPS.

## Repository map

| path | what it is |
|---|---|
| [STRATEGY.md](STRATEGY.md) | the full research log: every test, its numbers, what was kept or rejected and why |
| [DATA_ACCESS.md](DATA_ACCESS.md) | data sources, and how each API behaviour was verified live |
| `pmlib/`, `collect_*.py`, `discover_*.py`, `build_positions.py`, `compute_metrics.py` | the data pipeline |
| `walk_forward.py`, `sweep_*.py` | the walk-forward and the experiments |
| [papertrader/](papertrader/) | the live paper-trading bot, its re-ranker (`rebalance.py`) and tests (`smoke_test.py`) |
| `review_period.py`, `export_project.py`, `docs/make_readme_chart.py` | reporting |
