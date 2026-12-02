# Polymarket copyable-skill research — result

_Generated 2026-09-09 23:46 UTC. Window 2025-09-08 to 2026-09-08._

## Gate result

**PASS.** persistence found under: mean_ret_per_dollar, t_stat, pnl_per_day, net_pnl

Period A = A (V1 era, 2025-09-08 to 2026-04-28)  
Period B = B (V2 era, 2026-04-28 to 2026-09-08)

The split is the CLOB V2 migration, not the midpoint of the year. Splitting at the midpoint would have placed a platform-wide regime change inside period B, making a null result impossible to distinguish from the migration breaking the mapping.


### All wallets

Wallets clearing 20 resolved positions in both periods: **2331** (period A pool 4455, period B pool 3571).

Of those, **187 were dropped** for insufficient API completeness — the data API returns taker fills only, so a maker-heavy wallet's reconstructed history covers too little of what it actually did to score. **2144** wallets remain.

| period A ranking metric | n | Spearman ρ | p | top-decile B | population B | difference | 95% CI | verdict |
|---|---:|---:|---:|---:|---:|---:|---|---|
| cap_weighted_ret | 2144 | +0.2831 | &lt;1e-15 | -0.0273 | -0.0440 | +0.0167 | [-0.0063, +0.0392] | no |
| mean_ret_per_dollar | 2144 | +0.2852 | &lt;1e-15 | -0.0016 | -0.0440 | +0.0424 | [+0.0142, +0.0766] | pass |
| t_stat | 2144 | +0.2784 | &lt;1e-15 | +0.0056 | -0.0440 | +0.0496 | [+0.0264, +0.0795] | pass |
| pnl_per_day | 2144 | +0.2716 | &lt;1e-15 | -0.0124 | -0.0440 | +0.0316 | [+0.0122, +0.0503] | pass |
| net_pnl | 2144 | +0.2705 | &lt;1e-15 | -0.0136 | -0.0440 | +0.0304 | [+0.0094, +0.0508] | pass |


### Market makers excluded

Wallets clearing 20 resolved positions in both periods: **2331** (period A pool 4455, period B pool 3571).

Of those, **187 were dropped** for insufficient API completeness — the data API returns taker fills only, so a maker-heavy wallet's reconstructed history covers too little of what it actually did to score. **1890** wallets remain.

| period A ranking metric | n | Spearman ρ | p | top-decile B | population B | difference | 95% CI | verdict |
|---|---:|---:|---:|---:|---:|---:|---|---|
| cap_weighted_ret | 1890 | +0.2798 | &lt;1e-15 | -0.0334 | -0.0452 | +0.0119 | [-0.0126, +0.0361] | no |
| mean_ret_per_dollar | 1890 | +0.2784 | &lt;1e-15 | -0.0051 | -0.0452 | +0.0401 | [+0.0094, +0.0776] | pass |
| t_stat | 1890 | +0.2715 | &lt;1e-15 | +0.0045 | -0.0452 | +0.0498 | [+0.0249, +0.0818] | pass |
| pnl_per_day | 1890 | +0.2692 | &lt;1e-15 | -0.0107 | -0.0452 | +0.0345 | [+0.0121, +0.0570] | pass |
| net_pnl | 1890 | +0.2632 | &lt;1e-15 | -0.0073 | -0.0452 | +0.0379 | [+0.0151, +0.0600] | pass |


### How robust is the top-decile advantage?

This is the part that decides whether the pass means anything. Wallet returns have a heavy right tail, so a decile mean can be set by one or two wallets. Under the equal-weighted metric this was not hypothetical: two wallets of 189 carried the entire top-decile mean, and removing them flipped it negative. Those two turned out to be longshot sprayers — one scored +5.43 equal-weighted return per dollar in period A while losing $5,730 on the same positions — which is why the primary metric is capital-weighted.

| statistic | top decile | population | difference |
|---|---:|---:|---:|
| mean | -0.0334 | -0.0452 | +0.0119 |
| 10% trimmed mean | -0.0220 | -0.0419 | +0.0199 |
| median | -0.0167 | -0.0302 | +0.0135 |
| share profitable | 41.3% | 27.6% | — |

Median difference 95% CI: **[+0.0037, +0.0272]**

Mean of the top decile after removing its largest values:

| dropped | mean |
|---:|---:|
| 0 | -0.0334 |
| 1 | -0.0365 |
| 2 | -0.0386 |
| 5 | -0.0432 |
| 10 | -0.0502 |

Top decile against **zero** (not against the population): t = -2.84. Distinguishable from zero.


**One asymmetry worth stating.** The gate can only score wallets present in *both* periods — a wallet that stopped trading after period A has no period B to measure. That is a survivorship filter, and it runs in the direction that makes persistence *easier* to find, not harder: wallets that blew up or quit are dropped from the test. A positive result therefore needs discounting for it. A null result, by contrast, is strengthened by it — no persistence was found even among the wallets that survived to be measured.


A pass requires both a positive rank correlation unlikely under the null *and* a top-decile advantage whose confidence interval excludes zero. Either alone is insufficient: at these sample sizes a ρ of 0.03 can be 'significant' and economically meaningless, and a decile gap can be one lucky wallet.

## Candidates

Period A top decile, market makers already excluded, ordered by period A mean return per dollar risked.

| # | wallet | A ret/$ | A t-stat | A positions | B ret/$ | B positions | maker % | top-1 concentration | median hold |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---|
| 1 | `0x1590a24443f6e34cb5dcfa931ef20b7c74df000d` | +0.5184 | +0.73 | 1624 | -0.1093 | 1598 | 0.00 | 0.77 | 0h |
| 2 | `0xea8adf8574678de1be4319f71020d9776bb5c2d3` | +0.1340 | +1.10 | 40 | -0.3493 | 66 | n/a | 0.84 | 0h |
| 3 | `0x54c07612771e38ccd18810bf0a925637b392a338` | +0.5691 | +0.86 | 697 | +0.1418 | 183 | n/a | 0.57 | 2d |
| 4 | `0x7d52c10fdacd7624846433cdf838044884dc0c1c` | +1.0390 | +1.30 | 28 | -0.1279 | 134 | n/a | 0.26 | 2h |
| 5 | `0xbb0bd109b9f0c2a59b8819c466f064cf65ab3790` | +2.0436 | +1.57 | 110 | +0.3318 | 113 | n/a | 0.82 | 0h |
| 6 | `0xdeb8db73b961555d240ab89881a06e0dff046bd6` | -0.0320 | -0.66 | 155 | -0.1441 | 38 | n/a | 0.91 | 10h |
| 7 | `0x4386f157cc84a8c034cbe002281028f363393319` | -0.0950 | -1.05 | 74 | -0.1759 | 53 | n/a | 0.93 | 7h |
| 8 | `0x853c37a959a5791b849e3f3225c7f5963746bd03` | +0.3480 | +2.03 | 255 | +0.0551 | 231 | n/a | 0.68 | 17h |
| 9 | `0xf57d550988804398617ee746bd2fd60c82dbf322` | +0.7428 | +1.64 | 162 | +0.4396 | 111 | n/a | 0.21 | 16h |
| 10 | `0x847c2098e27b41a3d6e5c4f9e1cb6a5d8a249ff8` | -0.0832 | -0.31 | 93 | -0.1332 | 1132 | n/a | 0.45 | 39h |
| 11 | `0x71abe97b83eaba3f06cb04fd4d9a03ee37d2f015` | +0.4692 | +1.70 | 148 | -0.1221 | 83 | n/a | 0.54 | 7d |
| 12 | `0x0dedae6a02ea2ff8018ba5f277632919ed1c9025` | +0.4796 | +2.62 | 321 | +0.1831 | 259 | 0.00 | 0.22 | 21h |
| 13 | `0x6eb52a358f56a0d1d9b0cf712bbc7fd94490d941` | -0.0469 | -0.24 | 57 | -0.1822 | 23 | n/a | 0.22 | 5h |
| 14 | `0x27cf4927cf19fe4988e04f896d233bd494fa979a` | +0.2112 | +0.98 | 22 | -0.0224 | 1014 | 0.00 | 0.97 | 0h |
| 15 | `0xa25ad6a93e5649cfb80a8933e558879418d404b7` | +0.0120 | +0.09 | 202 | -0.1124 | 1424 | n/a | 0.54 | 23h |
| 16 | `0x8df92602ec9c454e8099d9dc4a3f0d21daa0468c` | -0.1963 | -2.72 | 315 | +0.1510 | 171 | n/a | 0.79 | 29h |
| 17 | `0x67aa461d99eb5b95eefda2eed7af8f4efc0f8f46` | +0.0182 | +0.16 | 181 | -0.1754 | 183 | n/a | 0.81 | 3h |
| 18 | `0x4a15636fa6d31e440156b44c829feb8b7c27f847` | +0.2461 | +1.14 | 29 | -0.2000 | 533 | n/a | 0.09 | 0h |
| 19 | `0x9419ed12e137c08d2a74ba2db1f1fb82e28b4201` | +0.2433 | +0.94 | 58 | -0.1325 | 134 | n/a | 0.31 | 5h |
| 20 | `0xc5a3b3c986058c3f2ba7f4332bbfcced9b10883a` | +0.1851 | +1.75 | 72 | -0.0087 | 73 | n/a | 0.20 | 4d |
| 21 | `0x878965f1bd8bb407309c323e72510cd17f81257b` | +0.1139 | +3.11 | 607 | +0.0236 | 401 | n/a | 0.06 | 0h |
| 22 | `0x53844a24ad8437826c41d3548648bdb5d8eae3b3` | +0.2846 | +1.05 | 370 | +0.0297 | 2243 | n/a | 0.63 | 0h |
| 23 | `0x206191d01c411a5b346d11a2df2d463a356b8ec9` | -0.0561 | -0.34 | 73 | -0.0688 | 130 | 0.00 | 0.48 | 31h |
| 24 | `0x6ef6440fb16d02e7e0d2f77a6a716828371e9b93` | +0.0770 | +0.37 | 22 | -0.0145 | 1102 | n/a | 0.47 | 4h |
| 25 | `0x559b850620cd9ee1136d48484c1f374fc5d44959` | +0.2375 | +1.59 | 43 | -0.0176 | 136 | n/a | 0.32 | 4h |
| 26 | `0xcc36dfa5cf09cccc4bf668609c30df3117cb9e9f` | -0.1004 | -0.72 | 58 | -0.3854 | 46 | n/a | 0.13 | 17d |
| 27 | `0xcc2620f9e3cb4498e8aea556764ec341357932ca` | +2.6091 | +0.92 | 39 | -0.1907 | 138 | n/a | 0.59 | 8h |
| 28 | `0x4a8accbbcb898b0d9218d98ae83d2dd87000e4cd` | +0.2294 | +0.99 | 49 | -0.0962 | 71 | n/a | 0.18 | 23h |
| 29 | `0xc666933d0429b82089b7177c1ec817d1f4c18d00` | -0.0047 | -0.01 | 66 | +0.0445 | 595 | n/a | 0.58 | 3h |
| 30 | `0xe8c20fd0542de42dd53682c2d3bb58717b093048` | -0.1702 | -0.79 | 48 | -0.3086 | 67 | n/a | 0.31 | 16h |
| 31 | `0x732f92a77d0d7d9f3a2bca0ed6b5dd5b52b3201e` | +0.1688 | +0.34 | 45 | -0.2010 | 325 | n/a | 0.38 | 31h |
| 32 | `0x5e020e19bc4cc2cd24ab9b406604ee9df02ab178` | +0.1289 | +0.46 | 535 | -0.0853 | 1680 | 0.04 | 0.31 | 4h |
| 33 | `0xbc2f09374d30ef03241e05044e209d918d67feba` | -0.0960 | -0.75 | 43 | -0.5765 | 26 | n/a | 0.39 | 41d |
| 34 | `0xf8947e4c3b9c32348201b9b56029ab68254e6d64` | +0.1819 | +3.72 | 300 | -0.0413 | 975 | n/a | 0.03 | 0h |
| 35 | `0x579543fca99083decae727cb602d305bac27ff38` | +0.0777 | +0.86 | 266 | +0.0971 | 104 | n/a | 0.07 | 0h |
| 36 | `0xa6766cd5995896bd3515023b519132a83e3ea4c5` | +0.0522 | +0.50 | 445 | -0.1293 | 204 | n/a | 0.06 | 3h |
| 37 | `0xc76d54d38c7b46616333567e809b6cddc4713cfb` | +0.2003 | +1.97 | 1474 | +0.5638 | 22 | n/a | 0.09 | 0h |
| 38 | `0xe8725f4bd4de73c888dda35c4850f702c322819a` | +0.1393 | +0.62 | 52 | -0.0258 | 1293 | n/a | 0.23 | 5h |
| 39 | `0x2843d543c60a54106f572ab74f0e2e04f293b3d2` | +0.1023 | +1.42 | 466 | -0.0336 | 613 | 0.00 | 0.10 | 14h |
| 40 | `0xc72d7dcdb23597d143a83536fb97b1d7db7efc21` | +0.1699 | +0.99 | 45 | +0.2389 | 129 | n/a | 0.21 | 5h |

## Panel construction

The panel is **not** the leaderboard. It comes from two complementary unbiased sources:

1. **Uniform on-chain block sampling** — evenly spaced windows across the year, capturing every wallet that filled in them. Survivorship-free: a wallet that blew up in month 3 is as visible as one still winning. Activity-weighted, so it favours high-frequency traders.
2. **Stratified market sampling** — markets drawn across resolution months and categories, taking every wallet that traded them. Weights by market rather than by wallet activity, so it recovers the low-turnover trader that block sampling would essentially never draw.

Using only the first would have replaced leaderboard bias with a frequency bias, which is the same mistake in a different direction.

| quantity | count |
|---|---:|
| markets resolving in window | 2,778,626 |
| with clean binary resolution | 2,731,866 |
| wallets seen by block sampling | 199,525 |
| wallets seen by market sampling | 250,606 |
| wallets in the collected panel | 5,998 |
| fills collected | 16,046,849 |
| fills with exact chain maker/taker + fee | 17,916 |
| positions reconstructed | 8,375,203 |
| positions with a known outcome | 7,584,824 |

## Reliability and what these numbers cannot support

- **t-statistics are unreliable for 1303 of 9077 wallet-periods** (fewer than 30 resolved positions). They are stored but flagged, and should not be read as evidence of skill.

- **368 wallets hit the data API's 10,000-fill ceiling**, of which 0 (0%) were backfilled from chain. The remainder have truncated period A history, which biases them toward looking less active than they were. They are in the panel but their period A metrics understate their trade counts.

- **782449 positions show more shares sold than bought**, meaning shares were acquired outside the order book (minting a full set, or a neg-risk conversion). These are excluded from return statistics rather than being given a fabricated entry price.

- **Fees are exact for 10363 of 8375203 positions and estimated for 8364840.** Exact fees come from the chain `fee` field; estimates apply the market's own feeSchedule weighted by the wallet's measured maker share. Estimated fees are unbiased in expectation but noisy per position.

- **Fee-adjusted profit is a counterfactual, not a reconstruction.** Per the brief it applies the *current* schedule per trade — what these traders would net under today's fees. V1-era fills actually paid a different formula (roughly `0.1·(1−p)·size`), so this is not what they historically paid. It is the right quantity for deciding whether to follow someone today, and the wrong one for reconstructing their past bank balance.

- **The +5s edge-decay lag is not measurable on this platform.** There is no order-book snapshot history, and the price only exists where a trade happened. Observed inter-trade gaps run from ~14s on the busiest markets to over 2,000s on ordinary ones. Short lags are reported as coverage percentages, never interpolated.

- **Period lengths are unequal** (A = 232 days, B = 133 days) because the split is the migration date. Cross-period comparisons use rate-normalised or scale-free quantities.

## Step 4 — edge decay

How much of a candidate's edge is still on the table if you enter later. Retention is the edge at +lag as a fraction of the edge at their fill price, using the market's own resolution. A lag is only counted where a real trade landed within half the lag of the target time **and strictly after** the candidate's own fill — otherwise the candidate's fill matches itself and short lags show no decay by construction.

| lag | observable | median edge retained | mean edge retained |
|---|---:|---:|---:|
| +5s | 50.2% | 100.0% | 105.0% |
| +30s | 51.5% | 100.0% | 94.7% |
| +2min | 54.6% | 93.4% | 83.5% |
| +10min | 38.5% | 100.0% | 85.8% |

**The edge is not speed-sensitive.** It survives minutes, not milliseconds — a copier entering two minutes after the candidate keeps most of it. Latency is therefore not the binding constraint on copying these wallets, which matters because it means a slower execution venue does not by itself destroy the signal.

## Step 4 — what copying them would actually have paid

Every candidate's positions opened in the last 90 days.

| | |
|---|---:|
| candidates with scored positions | 166 of 189 |
| aggregate capital at risk | $8,301,744 |
| aggregate net P&L | $+223,401 |
| **aggregate return** | **+2.69%** |
| candidates profitable | 107/166 (64%) |
| median net P&L | $+0 |
| median win rate | 85% |
| **aggregate excluding the single best wallet** | **$-2,159** |

The whole gain is one wallet. It made $+225,559; the other 165 together made $-2,159. This is the same pattern the gate showed, appearing again in a completely separate window and on a different measure — profit on this platform is not spread across identifiable skilled traders, it is concentrated in individual outcomes.

**What ranking on the t-statistic actually selects.** 58 of 166 candidates show a last-90-day t-statistic above 5, with a median win rate of 100%, a median return of +0.0012 per dollar and a median net P&L of $+1. These are near-certainty scalpers: they buy 95-99c favourites and win almost every time for a fraction of a percent. The t-statistic rewards consistency, and the most consistent thing available is a near-certainty, so it selects traders whose edge is real, tiny, and capacity-limited. That is why the top decile lands at breakeven rather than at a profit.

## Step 4 — does a mix of them help?

- Median market overlap between candidate pairs: **0.00** (max 0.49) — they mostly trade *different* markets, so a portfolio does spread risk.
- But across the 1894 pairs that do share markets, the median correlation of their position returns is **+0.598**. Where they collide they are making the same bet.

So combining candidates diversifies, but not where it counts: the overlapping positions are the ones a copier would be doubling into. Following ten wallets into the same market is one position with ten sets of fees — the most likely mechanical reason a ten-wallet copy bot underperforms its constituents.

## Charts

- `charts/period_a_rank_vs_period_b_return.png`
- `charts/edge_decay.png` (only produced if the gate passed)

## Reproducing

Data access verification: `DATA_ACCESS.md`. All constants: `config.py`. Logs: `logs/`. Database: `data/polymarket.db`.
