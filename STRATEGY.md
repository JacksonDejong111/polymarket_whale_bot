# The best copy strategy found, and what it is worth

Signal discovery only. There is no execution code here and this is not advice.

## Read this first: the headline figures below were too high (2026-09-14)

Two faults in the evaluation -- not in the bot -- inflated every walk-forward
figure in this document.

**1. The ranking saw outcomes it could not have known.** Every sweep ranked
wallets on all positions entered in the ranking window, including positions that
settled after the window closed. Most of that late P&L is long-dated futures --
Fed decisions, the World Cup winner, Iran, Venezuela -- that resolved one to three
months later, during the fold being scored. Ranking only on outcomes settled by
the ranking moment, the only thing a live ranking can do, takes the live rule from
10.66% to 8.36%. Letting the ranking see outcomes settled up to 30 days late still
gives only 8.78%, so this is futures, not last-day games. (`sweep_leak.py`)

| settled after the ranking moment | positions | capital | P&L |
|---|---:|---:|---:|
| under 1 day | 78 | $203,840 | +$30,693 |
| 1-7 days | 132 | $525,117 | +$18,814 |
| 7-30 days | 248 | $2,851,371 | +$187,539 |
| over 30 days | 216 | $3,362,292 | +$438,621 |

**2. Every setting was tuned on one schedule, and it was the luckiest.** All
walk-forwards re-ranked on the same five fold boundaries. Shifting that 61-day
schedule by 10 to 50 days did worse in all five shifts. (`sweep_phase.py`)

| re-rank schedule | ranked as before | settled outcomes only |
|---|---:|---:|
| on the fold boundaries | 10.66% | 8.36% |
| shifted 10 days | 6.58% | 3.86% |
| shifted 20 days | 9.00% | 7.13% |
| shifted 30 days | 7.85% | 7.72% |
| shifted 40 days | 2.19% | 4.24% |
| shifted 50 days | -1.42% | 3.36% |
| **mean** | 5.81% | **5.78%** |

The honest estimate of the live rule is about **+5.8% per 61 days before
slippage**, positive in all six phases. The edge exists; it is roughly half what
was reported. At the bot's own sizing it is worse still: the $500 cap trims the
large bets that carry the return, and after the 4.3% slippage measured live **the
live configuration is expected to lose about $1,090 every 61 days**. The
configuration recommended below is expected to make about $1,900
(`sweep_bot_scale.py`).

The live bot is untouched by the first fault -- it ranks in real time and can
only ever see settled outcomes. What changes is what to expect from it.

A third correction, smaller: the stake-size filter in the battery below measured a
position's FINAL size, which grows when a wallet tops up a bet already going its
way. Measured at the first order instead, the "under half their median" bucket
returns +14.84% rather than -11.88%, and filtering it out costs 0.19pp. Rejected.

## What survived honest testing

Everything here: ranking on settled outcomes only, all six schedule phases.

### Structure (`sweep_robust_config.py`)

Mean return across phases (worst phase, phases that made money), band 0.30-0.90:

| wallets | 30-day lookback | 61-day | 120-day | 180-day |
|---:|---|---|---|---|
| 3 | +6.9% (+3.7%, 6/6) | +9.8% (+5.4%, 6/6) | +12.5% (+9.9%, 6/6) | +13.7% (+12.0%, 6/6) |
| 5 | +5.9% (+2.5%, 6/6) | +7.4% (+1.7%, 6/6) | +9.4% (+4.4%, 6/6) | +13.7% (+11.2%, 6/6) |
| **10** | +4.1% (+0.8%, 6/6) | **+5.8% (+3.4%, 6/6)** live | +8.3% (+4.2%, 6/6) | +9.7% (+7.7%, 6/6) |
| 15 | +3.2% (+0.6%, 6/6) | +4.8% (+3.0%, 6/6) | +6.9% (+3.2%, 6/6) | +8.9% (+6.7%, 6/6) |
| 20 | +2.8% (+0.4%, 6/6) | +4.1% (+2.4%, 6/6) | +6.4% (+3.3%, 6/6) | +7.7% (+5.7%, 6/6) |
| 30 | +2.5% (+0.2%, 6/6) | +2.8% (-0.3%, 5/6) | +5.6% (+2.6%, 6/6) | +6.7% (+4.9%, 6/6) |

Monotone in both directions: a longer lookback beats a shorter one at every wallet
count, and a smaller list does at least as well as a larger one at every lookback
(three and five wallets tie at 180 days). That shape is hard
to produce by luck. It reverses two conclusions drawn earlier on the lucky schedule
with the leaky ranking: 61 days is not enough history, and ten is not the best
count. Whether a short list is just one wallet carrying the book is checked below.

Band, 61-day lookback, 10 wallets: 0.05-0.95 +5.0%, 0.20-0.90 +5.3%, 0.30-0.90
+5.8%, 0.30-0.95 +5.6%, 0.40-0.90 +6.2%, 0.50-0.90 +6.5%. The same gentle slope in
the lower edge appears at every wallet count. Raising the floor helps a little;
it is not where the return comes from.

### Trade rules (`sweep_candidates.py`), 10 wallets, 61-day lookback

Change from the live rule, in percentage points, in each schedule phase:

| rule | boundary | +10d | +20d | +30d | +40d | +50d | mean | phases | folds | capital |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| live rule return | 8.36% | 3.86% | 7.13% | 7.72% | 4.24% | 3.36% | 5.78% | | | |
| skip after 2 straight losses | +1.65 | +3.18 | +1.28 | +2.00 | +2.90 | +4.06 | **+2.51** | 6/6 | 23/30 | 83% |
| skip after 3 straight losses | +0.55 | +1.91 | +0.43 | +0.73 | +1.21 | +2.03 | +1.14 | 6/6 | 22/30 | 94% |
| skip competitions they lost on | +1.67 | -1.21 | +1.88 | +2.14 | +0.92 | +0.24 | +0.94 | 5/6 | 21/30 | 83% |
| **both** | +3.45 | +2.05 | +3.78 | +4.76 | +3.91 | +4.18 | **+3.69** | 6/6 | 24/30 | 69% |
| first order >= 0.5x their median | -0.96 | +0.11 | -0.53 | -0.03 | +0.50 | -0.22 | -0.19 | 2/6 | 13/30 | 90% |
| first order >= 1x their median | +2.73 | +1.93 | +0.84 | +0.70 | +1.22 | +0.75 | +1.36 | 6/6 | 20/30 | 80% |
| first order >= 5x their median | +9.48 | +8.94 | +4.74 | +1.41 | +8.69 | +4.28 | +6.26 | 6/6 | 20/30 | 36% |
| all three (with first order >= 0.5x) | +2.43 | +2.99 | +4.05 | +4.88 | +4.03 | +3.79 | +3.70 | 6/6 | 24/30 | 62% |

On the boundary schedule "both" returns 11.81% against 8.36%, a change of +3.45pp
with an interval of [+0.9, +6.8] resampling whole wallets, beating the live rule in
all five folds and lifting the worst fold from 1.40% to 6.16%.

**The losing-streak skip** survived everything thrown at it
(`sweep_streak_robust.py`): delaying every outcome by 3, 12 or 24 hours (+2.0 to
+3.1pp), merging outcomes that settle within 12 hours into one result so a single
bad slate cannot count twice (+2.47pp), and a placebo that skips after two straight
WINS instead, which hurts (-3.04pp). In that test the skipped positions returned
-0.48% against 12.44% for the kept ones. Wallets run hot and cold at short
horizons, and the skip steps out of the cold runs. It has to run with shadow
tracking: the bot must follow the outcome of trades it did NOT copy, or it never
learns the wallet has won again. The version that counts only copied losses and
sits out for a fixed time is weaker and noisier.

**Competition skips** are decided at each ranking from the selected wallets' own
record: a competition is skipped if they lost money on it in the ranking window,
with at least 1% of capital and 15 positions behind it. On the boundary schedule
NHL was flagged in three of five folds this way, and lost money in each of them.

**First-order size** is not adopted. The buckets do not line up (under 0.5x
+14.8%, 0.5-1x -20.0%, 1-2x +12.9%, 2-5x -0.5%, 5x+ +19.5%), and adding it to the
other two rules adds nothing but a smaller book.

### Putting it together (`sweep_final.py`)

Mean return across the six phases. "Ex-best" removes each fold's single best
wallet; "top wallet" is the largest wallet's average share of copied capital;
"worst fold" is the worst single fold in any phase. "Both" is the two trade rules
above.

| structure | rules | mean | worst phase | ex-best | worst fold | top wallet | positions/fold |
|---|---|---:|---:|---:|---:|---:|---:|
| 10 wallets, 61 days (live) | none | 5.78% | 3.36% | -0.14% | -17.08% | 45% | 666 |
| 10 wallets, 61 days | both | 9.47% | 5.91% | 0.74% | -9.51% | 43% | 472 |
| 10 wallets, 120 days | none | 8.27% | 4.16% | 2.72% | -8.92% | 47% | 485 |
| 10 wallets, 120 days | both | 12.32% | 8.52% | 5.03% | -3.74% | 48% | 355 |
| 10 wallets, 180 days | none | 9.69% | 7.71% | 2.96% | -0.70% | 49% | 414 |
| **10 wallets, 180 days** | **both** | **14.02%** | **12.38%** | **5.56%** | **-1.95%** | 51% | 298 |
| 5 wallets, 180 days | none | 13.72% | 11.25% | 2.21% | +1.18% | 66% | 193 |
| 5 wallets, 180 days | both | 19.76% | 16.12% | 2.53% | -7.29% | 67% | 133 |
| 3 wallets, 180 days | none | 13.72% | 11.98% | 1.35% | +5.61% | 80% | 88 |
| 3 wallets, 180 days | both | 21.09% | 17.87% | 3.76% | -3.51% | 81% | 54 |

Four things follow.

**The live rule is one wallet per fold.** Remove each fold's best wallet and its
return is -0.14%. Everything else it copies nets to nothing.

**A longer lookback is a real improvement.** At ten wallets it raises the mean
(5.78% to 9.69%) and, crucially, the return without the best wallet (-0.14% to
2.96%), and pulls the worst fold from -17% to -0.7%, while the top wallet's share
barely moves (45% to 49%). Six months of history finds more wallets worth copying,
not just a better star.

**Fewer wallets is not.** Cutting to five or three raises the mean but not the
return without the best wallet -- 5.56% at ten with both rules, 2.53% at five,
3.76% at three -- while the top wallet's share climbs to 67% and 81%. The extra
return is the best wallet being handed more of the money. That is a bet on one
wallet, and it is rejected as a structure.

**Both trade rules add about four points at ten wallets** (3.7 to 4.3 across the
three lookbacks) and more on shorter lists, and they raise the return without the
best wallet at every structure, so they are not riding one wallet either.
Raising the band floor to 0.50 helped at 61 and 120 days but not at 180 (13.38%
against 14.02%) and is not adopted.

### Long lookbacks pick wallets that have stopped (`sweep_activity.py`)

Six months of history ranks wallets that have since gone quiet: at an average
ranking, 2.0 of the top ten over 180 days (1.6 over 120) had placed no copyable
bet in the previous 30 days. A dormant wallet costs a backtest nothing -- it
contributes no positions -- but it quietly shrinks the list being followed.

Requiring a copyable entry in the days before each ranking, and filling vacated
places from further down, ten wallets with both rules:

| lookback, activity check | mean | worst phase | ex-best | worst fold | positions/fold |
|---|---:|---:|---:|---:|---:|
| 120 days, none | 12.32% | 8.52% | 5.03% | -3.74% | 355 |
| 120 days, active in the last 30 days | 11.93% | 8.24% | 4.36% | -3.02% | 429 |
| 120 days, active in the last 14 days | 10.54% | 8.03% | 3.09% | -3.53% | 491 |
| 180 days, none | 14.02% | 12.38% | 5.56% | -1.95% | 298 |
| 180 days, active in the last 30 days | 12.67% | 10.73% | 4.82% | +0.86% | 383 |
| 180 days, active in the last 14 days | 11.52% | 9.77% | 4.17% | +0.45% | 449 |

The check is a trade, not a free gain. Replacements come from further down the
ranking and earn less per dollar than the wallets above them, so the return falls
about 1.4 points at 30 days -- but there are 29% more positions and the worst fold
turns positive.

### How long a bet should take to settle (`sweep_settle_window.py`)

Every figure above measures return per dollar, which treats 10% in three hours
and 10% in three months as the same trade. The live book had filled up with
markets settling in December, which is what prompted the question. A market's
scheduled end arrives with the fill, so a cap on it is decided at entry like the
other rules.

| scheduled to settle | % of capital | per $ | median days held | per dollar-day |
|---|---:|---:|---:|---:|
| same day | 68.3% | 11.50% | 0.17d | 31.9% |
| 1-3 days | 3.7% | 39.90% | 1.96d | 15.6% |
| 3-7 days | 1.2% | 21.57% | 4.18d | 5.2% |
| 1-4 weeks | 12.9% | 12.84% | 15.18d | 0.77% |
| 1-3 months | 6.1% | 7.99% | 31.45d | 0.16% |
| over 3 months | 7.8% | 27.53% | 0.19d | 3.0% |

Capping it, across six schedules on the recommended configuration:

| cap | mean | worst phase | ex-best | per dollar-day | capital used |
|---|---:|---:|---:|---:|---:|
| within 1 day | 14.34% | 11.78% | 6.18% | 40.8% | 72% |
| within 3 days | 15.65% | 12.98% | 7.83% | 33.2% | 76% |
| **within 7 days** | **15.68%** | **13.07%** | **7.75%** | 29.6% | 78% |
| within 30 days | 14.64% | 12.60% | 5.28% | 4.9% | 92% |
| no limit | 14.02% | 12.38% | 5.56% | 2.0% | 100% |

A seven-day cap earns more per dollar, holds up better in the worst schedule, and
improves most on the measure hardest to fake -- the return with each fold's best
wallet removed, 7.75% against 5.56%. It also stops the bankroll being tied up:
29.6% per dollar-day against 2.0%.

Two cautions. **The per-dollar-day column is not a return forecast.** Capital
freed early only earns again if another signal exists, and this strategy is
limited by signals, not by money -- the live bot deploys about an eighth of its
bankroll. And **the scheduled end is a noisy field**: the "over 3 months" row
settled in a median of 0.19 days, so plenty of fast markets carry a far-future
placeholder end. A seven-day cap discards those; it wins anyway, which is also
why the cap is a week rather than a day.

### How many wallets (`sweep_wallet_count.py`)

Ten was chosen early and then held fixed. Re-tested on the full recommended
configuration -- 180-day lookback, both skip rules, the seven-day settle window,
six phases -- and scored in dollars as well as per dollar, because a longer list
trades more and the bankroll is only an eighth deployed:

| wallets | per $ | worst phase | ex-best | top wallet | positions/fold | staked | net $ | peak open |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 3 | 22.82% | 17.77% | 18.39% | 62% | 41 | $10,423 | +$1,464 | $3,272 |
| 5 | 24.91% | 18.65% | 14.98% | 45% | 87 | $15,131 | +$2,204 | $3,348 |
| **10** | 15.68% | **13.07%** | 7.75% | 32% | 224 | $32,143 | **+$2,723** | $3,944 |
| 15 | 13.63% | 10.82% | 6.82% | 28% | 366 | $44,457 | +$2,700 | $4,266 |
| 20 | 12.37% | 10.75% | 5.67% | 23% | 510 | $50,585 | +$2,348 | $4,515 |
| 25 | 11.77% | 8.94% | 5.43% | 22% | 635 | $54,632 | +$2,261 | $4,537 |
| 30 | 10.99% | 8.82% | 4.85% | 20% | 757 | $58,681 | +$2,025 | $4,603 |
| 40 | 10.02% | 7.80% | 4.21% | 18% | 1,068 | $66,136 | +$1,758 | $4,824 |

Return per dollar falls from five wallets onward and never recovers, and the
extra volume does not pay for it: **net dollars peak at ten**, are level at
fifteen, and decline from there. Doubling the list to twenty stakes 57% more
money to earn 14% less. Ten also has the best worst-phase figure of any length.

Two things this settles that earlier tests left open. **The bankroll is not the
constraint** -- peak capital open at once tops out under $5,000 even at forty
wallets, against a $10,000 bankroll, so the limit is edge dilution, not money.
(At 6% of their stake instead of 3%, peak exposure at ten wallets is about
$7,900, and scale becomes the binding choice instead.) And **about 30% of any
list never places a copyable bet at all**, whatever the length -- consistent with
the decay finding that wallets go quiet rather than bad.

One caution on the ex-best column: it removes one wallet, so it is a much harsher
test at forty than at three and the small-list figures are not comparable with
the large-list ones. Note also that adding the settle window lifted the five-wallet
ex-best from 2.53% to 14.98%, so a short list is less of a single-wallet bet than
`sweep_final.py` made it look -- it still earns fewer dollars.

### The market-maker screen, and what the bot cannot see

Measured on chain over three days, **76% of the followed wallets' fills are maker
fills** -- invisible to the data API, which returns taker fills only
(`probe_maker_share.py`). The top-ranked wallet is 90% maker; the Dota wallet is
0%. The research's own block samples agree: 13 of 13 sampled fills for that top
wallet were maker.

That reads as an alarm, because the panel was meant to exclude maker-heavy
wallets on two grounds -- their P&L is measured from a fraction of their activity,
and a maker's edge is not copyable once the resting order is hit. The screen turns
out not to be screening: `wallet_metrics.maker_pct` is NULL for eight of the ten
wallets currently followed, because the sampler needs 15 transactions and saw
between 3 and 13, and the exclusion only applies when the value is NOT NULL.

Applying it properly, using the unbiased block sample that does exist, makes
everything worse (`sweep_maker_screen.py`):

| screen | mean | worst phase | ex-best | positions/fold |
|---|---:|---:|---:|---:|
| **as it runs today (no maker screen)** | **15.68%** | **13.07%** | **7.75%** | 224 |
| sampled maker share over 50% | 8.42% | 6.62% | -2.45% | 319 |
| sampled maker share over 35% | 7.88% | 3.85% | -2.54% | 326 |
| over 35%, needs 8+ sampled fills | 8.86% | 6.48% | 0.25% | 319 |
| over 35%, unmeasured also dropped | 3.93% | 0.46% | -5.55% | 469 |

So the screen stays off, deliberately, and the original rationale is superseded by
the measurement. Copying a market maker's TAKER fills means copying the trades
where it chose to cross the spread -- the aggressive minority of its activity --
and those turn out to be worth copying. Two caveats stand: the block samples are
small, so this tests the filter's direction rather than any single wallet, and the
ranking does score wallets on a fraction of what they do. That limitation is now
accepted knowingly rather than by accident.

The coverage finding has one practical consequence. Reading fills from the chain
would reveal about four times as much wallet activity, but the extra is all maker
fills -- resting orders that a taker-copying bot cannot follow without becoming a
market maker itself. **The case for a chain trigger therefore rests on speed
alone**, not on coverage.

### At the bot's own sizing (`sweep_bot_scale.py`)

Every return above weights positions by the WALLETS' capital. The bot stakes 3% of
their stake capped at $500 a trade, so everything they bet above about $16,700 is
copied at the same $500. Replayed at that sizing, with the 4.3% slippage the live
ledger measured, in dollars per 61 days averaged over the six schedules:

| configuration | bot return | staked | gross | net of slippage | worst schedule | worst 61 days |
|---|---:|---:|---:|---:|---:|---:|
| live: 10 wallets, 61 days, no rules | 2.51% | $65,613 | +$1,685 | **-$1,090** | -$3,019 | -$12,813 |
| 10 wallets, 180 days, no rules | 6.38% | $46,686 | +$2,976 | +$928 | +$736 | -$5,395 |
| 10 wallets, 120 days, both rules | 8.87% | $39,756 | +$3,512 | +$1,728 | +$1,245 | -$4,373 |
| **10 wallets, 180 days, both rules** | **10.74%** | $32,395 | +$3,415 | **+$1,938** | +$1,124 | -$3,561 |
| same, active in the last 30 days | 9.13% | $41,387 | +$3,753 | +$1,892 | +$1,283 | -$5,872 |

This is the most important table in the document. The cap costs the live rule more
than half its return -- 5.78% on their capital, 2.51% at bot sizing -- because it
trims exactly the large bets that carry it, and after slippage **the live
configuration is expected to lose about $1,090 every 61 days**. The recommended
configuration is expected to make about $1,900, and does in every schedule, while
staking half as much. "Staked" is total stakes placed over 61 days, not bankroll:
the median copied position settles within hours, so the same dollars go round many
times. Per-token exposure caps and bankroll limits are not modelled, and the
slippage figure comes from 90 fills, so every net number here is approximate.

The 30-day activity check makes the same money (+$1,892) on more stake with a
worse worst stretch. Not adopted: the dormant places cost nothing.

### Recommendation

```
Universe      the research panel, minus market-maker-like and incomplete wallets
Ranking       total net P&L over the trailing 180 days, counting only outcomes
              already settled at the moment of ranking
Selection     top 10 wallets
Trade filter  moneyline only, entry 0.30-0.90, their stake >= $50
Skip          a wallet's new entries while its last 2 resolved copyable positions
              were both losses, until one wins -- tracked on every copyable
              position it takes, copied or not
Skip          any competition the selected wallets lost money on in the ranking
              window, with >= 1% of capital and >= 15 positions behind it
Skip          markets scheduled to settle more than 7 days out
Sizing        3% of their stake, capped at $1,000
Rebalance     every 61 days
```

Before slippage on their capital: 15.68% per 61 days across six schedules, worst
schedule 13.07%, 7.75% with each fold's best wallet removed -- against 5.78%,
3.36% and -0.14% for the live rule. Without the settle window the same
configuration returns 14.02%. At bot sizing after slippage the two skip rules
alone were worth about +$1,900 per 61 days against about -$1,100 for the live
rule; that figure predates both the settle window and the $1,000 cap, so it is
the floor of the case rather than the case.

What to be careful about:

- **It was picked after about seventy variants.** The pieces were tested one at a
  time before being combined, and each holds across six schedules, but the six
  schedules share most of their positions. That rules out schedule luck, not luck.
  Expect less than the tables.
- **It is still concentrated.** The largest wallet takes half the copied capital,
  and 5.56% of the 14.02% survives removing each fold's best wallet.
- **180 days reaches before the data for the first folds**, which rank on 61 and
  122 days whatever the setting. The evidence that 180 beats 120 comes from
  March-September 2026.
- **The panel is not the universe `papertrader/rebalance.py` ranks.** That script
  ranks a wider set of wallets, most of them never in this research.
- **Slippage was measured on the current list only.** A different list trades
  different markets, and 90 fills is a small sample.

Built into the paper bot on 2026-09-14 (`papertrader/`):

1. **180-day ranking.** `REBALANCE_LOOKBACK_DAYS` defaults to 180. `rerank.py`
   ranks only on outcomes settled by the end of the data; `rebalance.py` only ever
   scored markets resolved inside its window, and now reads up to the data API's
   10,000-fill ceiling per wallet instead of stopping at 6,000.
2. **Competition skip list.** Both ranking scripts write `skip_competitions.json`
   from the new list's own record; the bot reloads it and refuses new positions
   there (`pmpaper/competitions.py`).
3. **Losing-streak bench.** Every copyable position a followed wallet opens is
   tracked to settlement from their fills in a `shadow` table, copied or not; a
   wallet whose last two results are losses has its new positions skipped until
   one wins (`pmpaper/streak.py`). Benching and reinstatement are Telegram
   messages, and the daily report counts what each rule skipped.
4. **Settle window.** `MAX_DAYS_TO_SETTLE` defaults to 7. The market's scheduled
   end is cached on first sight, so the check costs one lookup per market and
   nothing after (2026-09-15).
5. **Capacity measurement.** Every copied buy now walks the whole order book and
   records what the stake would really have cost and how much of it the resting
   orders could absorb (`quote_vwap`, `quote_fillable`). Paper trading fills in
   full at their price however thin the market, so this is the one cost it cannot
   otherwise show. `SIZE_TO_DEPTH` turns it from a measurement into a sizing rule
   and ships OFF: switching it on changes what the ledger commits, which is a
   decision for the day real money starts, not during a forward test.
6. **Stop rules.** Four thresholds, set in advance from the research distribution
   and reported in the daily digest: return per dollar over the trailing 61 days,
   drawdown against bankroll, slippage, and one wallet's share of stake
   (`pmpaper/tripwire.py`). Nothing halts automatically -- with real money that
   decision belongs to a person, and this is the alarm rather than the switch.

All four are decided per position at its first buy, as tested: adds follow that
decision, and a position already open is never refused.

Three fixes found while the bot was running, all 2026-09-15:

- **Resolution was broken.** Gamma's `/markets?condition_ids=` returns an empty
  list once a market closes, so the cache never learned that anything had
  resolved -- 95 cached markets, none marked closed, while positions in them had
  already paid out. Every settlement was arriving through reconciliation instead,
  positions in dropped wallets sat open for days, and the bench could never fire
  because no tracked position ever reached a result. The lookup now reads the CLOB
  market object, which reports `closed` and a per-token `winner` for open and
  settled markets alike.
- **The loop stalled itself.** Reconciliation ran all ten wallets every tenth
  cycle -- up to forty paged requests at half a request a second. The sweeps now
  run every cycle on a budget, the ten feeds are fetched in parallel, and the poll
  interval is 20 seconds. Measured on the ledger, the bot's own contribution was
  never the main delay: in 67% of polls even the freshest fill was already more
  than two minutes old when the feed published it.
- **Dropped wallets were unwatched.** Reconciliation only covered followed
  wallets, so an exit by a wallet a rebalance had dropped was never mirrored. It
  now covers any wallet still holding a copied position.

One more, 2026-09-17:

- **A two-sided bet could bench a wallet.** Results booked in the same sweep
  were ordered arbitrarily, so when a wallet held both sides of one market, the
  side that had to lose could count as its latest result. That is how 0xf3ce7f04
  was benched on 2026-09-15: Daxak Club vs VooDooSh Club, bought both ways, lost
  $806 on one side and won $251 on the other. The research's sort counts the loss
  first and the win last, and the bot now does the same.

### Live ledger checks (2026-09-29, 176 settled positions)

Measured on the paper ledger, not the research data. Every figure here rests on
two weeks and one dominant wallet, so treat them as observations, not results.

- **The lag is the feed, not the bot.** Across every poll on 2026-09-29 the
  freshest fill available was already 104-569s old (median 304s), and the book was
  quoted in the same second the fill was seen. One poll took in 16 fills and
  applied them inside one second. Nothing queues inside the loop; the wait is the
  data API's publication delay, and only a chain trigger goes below it.
- **`POLL_SECONDS` never took effect.** Gaps between polls that found fills are
  exactly 60, 120 or 180 seconds, never 20 or 40: the server's `.env` still sets
  `POLL_SECONDS=60` from the deployment template, which overrides the 20 the code
  now defaults to. Worth about 20s of a 300s wait once fixed.
- **The lag currently pays.** The same dollars bought 1.53% *more* shares than
  their own fills got, because their taker orders move the Dota book and it drifts
  back before the bot arrives. Cost of following: -$112.93 over 177 settled, under
  5% of booked P&L.
- **Flat sizing, checked live.** $5 on every position instead of 3% of theirs:
  +$84.14 booked on $880 staked (9.56% per dollar against 11.83% actual), and
  **-$0.44 after measured slippage** against +$2,424 for the real sizing. The bad
  fills are on the small positions, which equal weighting promotes. Same direction
  as `sweep_sizing.py` out of sample (0.40% flat against 10.66% mirrored).
- **The bench is behind, so far.** 14 skipped positions have settled and 9 of
  them won; copying them would have added **+$334**. The 2026-09-26 episode is the
  shape of it: four losses on 09-25 and one on 09-26 benched the wallet at 01:31,
  it skipped three winners, and a win lifted it at 08:38. The research measured
  +2.5 points per 61 days over five folds and six schedules, which 14 positions
  cannot overturn -- the rule defends against a wallet that stops working, not
  against a bad slate. Tracked, not changed.

### Check-in 2026-10-22 (`review_period.py`, 338 settled positions)

**Live record.** Since inception +$4,142 booked, +$4,076 after measured
slippage, on $47,776 staked (8.5% per dollar). Since 2026-09-29: +$2,413 after
slippage on 168 settled, by week +$1,253, +$1,480, +$310, -$631. Realised P&L
peaked at +$4,754 on 2026-10-21 and sits $569 below it; the deepest fall,
-$1,347 (13.5% of bankroll), was 2026-09-30 to 10-02 and has been recovered.
0xf3ce7f04 took 92% of the stake opened since 09-29 and 85% over 61 days.

**Eight of ten wallets produced nothing the bot could copy.** Over the three
weeks: HongYunX (last trade 09-15), c4c4 (04-20), cddb (03-29) and RevengeProsper
(04-26) placed no bet at all -- the NHL and NBA seasons did not bring the last two
back. ProfessionalPunter placed three. Erasmus, WarriorPooh and tsihkodiives trade
only long-dated or long-shot markets the rules refuse. ScroooogeMcDuck returned
with two copies (+$900) and eight NHL bets the competition skip refused.

**The bench, tested by the wallet's pace** (`sweep_bench_by_pace.py`). Live, the
bench has skipped 35 settled positions, 22 of which won, worth +$534 had they been
copied -- the hypothesis being that two straight losses mean nothing for a wallet
betting several times a day. The research rejects it:

| 10 wallets, 180 days, competition skip, six phases | mean | worst phase | ex-best |
|---|---:|---:|---:|
| **bench as live** | **14.28%** | **12.44%** | **6.26%** |
| no bench | 11.55% | 10.00% | 3.54% |
| outcomes within 12h count as one result | 14.38% | 12.51% | 5.91% |
| no bench for wallets placing 3+ bets a day | 13.80% | 12.02% | 5.68% |

For 0xf3ce7f04 itself, in every phase it was selected, the 250 positions the bench
skipped returned **-8.68% per dollar** (54.8% won) against +12.72% for the 1,794
it copied (64.2% won). The 35 live positions sit inside the noise of that: a 63%
win rate on 35 has an interval of roughly 47-79%. Unchanged.

**What the next re-rank should be** (`sweep_rerank_design.py`). Fifteen wallets
and the activity check were each tested alone; together, and with activity defined
as a bet the live bot would actually have copied, they are worse:

| full recommended configuration | per $ | worst phase | ex-best | top wallet | positions | net $ | worst fold $ |
|---|---:|---:|---:|---:|---:|---:|---:|
| **10 wallets, no activity check (live)** | **15.68%** | **13.07%** | **7.75%** | 32% | 224 | **+$2,723** | **-$2,625** |
| 10, a copyable bet in the last 30 days | 13.78% | 11.57% | 6.57% | 30% | 309 | +$2,721 | -$4,741 |
| 10, the same and settling within 7 days | 13.46% | 10.74% | 6.25% | 29% | 318 | +$2,614 | -$4,753 |
| 15 wallets, no check | 13.63% | 10.82% | 6.82% | 28% | 366 | +$2,700 | -$3,796 |
| 15, a copyable bet in the last 30 days | 11.49% | 9.13% | 4.61% | 25% | 458 | +$2,193 | -$5,107 |
| 15, the same and settling within 7 days | 11.44% | 8.82% | 4.62% | 24% | 472 | +$2,198 | -$5,109 |

Every remedy for silent wallets buys trades and lower concentration with the same
money or less and a deeper worst two months. The silent places stay free, and the
scheduled re-rank removes three of the four anyway: a 180-day window opened in
mid-May holds none of c4c4's, cddb's or RevengeProsper's trades.

**Fixed before that re-rank.**
- `rebalance.py` sampled each finalist's maker share and excluded any above 35%.
  The validated ranking never applied that screen, and applied to the research it
  roughly halved the return (15.68% to 7.88%, "The market-maker screen" above).
  The November re-rank would have chosen a list the research rejected. It is now
  measured and printed but excludes nobody (`REBALANCE_MAKER_SCREEN=0`).
- The drawdown stop rule reported the deepest fall ever, so a recovered fall read
  as live. It now shows the current distance from the peak beside it.
- `POLL_SECONDS=20` is in effect since the `.env` fix: gaps of 20 and 40 seconds
  appear between polls, and the freshest fill per poll has a median of 161-219s
  across the three weeks against 272-301s before.

### Data API v1 retired (2026-11-02)

Polymarket switched off version 1 of the data API on 2026-11-02; every route has
answered 410 since, so the bot saw no fills from any wallet until the port on
2026-11-06. Version 2 differs in shape, not substance: rows sit under `data`,
fields are snake_case, and paging is by cursor (an `offset` is a 400).
`pmpaper/dataapi.py` translates rows back to the old names, so the ledger, the
dedup keys and the reports are unchanged.

Two things checked before trusting it:
- **`/v2/trades` is still taker fills only**, the half the strategy was
  validated on. On one of 0xf3ce7f04's trades, the four wallets on the resting
  side were missing from `/v2/trades` and present in `/v2/activity`, all four.
  The poller must never move to `/activity`.
- **A gap must not be booked with hindsight.** Resuming, the bot fetches every
  fill since each wallet's watermark (cursor paging, `CATCHUP_PAGES`), but a fill
  first seen more than `MAX_FILL_AGE` (30 minutes) after it happened is recorded
  and fed to the shadow ledger, never copied: at their price, days later, it is
  a trade no follower could have made, often in a market already settled. No fill
  in normal running had ever arrived more than 653 seconds late. Rehearsed on a
  copy of the 2026-10-21 ledger against the live API: 839 missed fills recorded,
  none copied, 183 positions added to the shadow ledger, and the next cycle found
  nothing left to fetch.

The research collectors (`collect_fills.py`, `discover_by_market.py` and the
probes) still call version 1 and need the same port before the research
database can be refreshed. The bot and `rebalance.py` do not depend on them.

### Who the rules select today (`rank_current.py`)

Ranked at the end of the research data (2026-09-09) on settled outcomes only.
"Copyable" is what the bot would copy: moneyline, 0.30-0.90, their stake >= $50.

180-day lookback, no activity check -- 3 of 10 already followed, 4 dormant:

| # | wallet | net P&L | copyable positions | copyable P&L | last copyable bet | followed |
|---:|---|---:|---:|---:|---|---|
| 1 | 0xc72d7dcdb23597d143a83536fb97b1d7db7efc21 | +518,333 | 98 | +499,232 | 2026-09-05 | yes |
| 2 | 0x853c37a959a5791b849e3f3225c7f5963746bd03 | +353,223 | 159 | +48,571 | 2026-09-06 | |
| 3 | 0xf3ce7f04dde4f8c5aed19a20e5ecd8520e5ca57a | +305,441 | 1,207 | +295,075 | 2026-09-07 | yes |
| 4 | 0x6db983ff1cbc85249e64e6ccd101aaa613ba4ab5 | +249,095 | 107 | +20,809 | 2026-09-06 | yes |
| 5 | 0xc35049bc7b6bd28a49a40b261466ca91aad63669 | +180,762 | 67 | +177,364 | 2026-08-21 | |
| 6 | 0x1455445e9a775cfa3fe9fc4b02bb4d2f682ae5cd | +130,710 | 602 | +67,065 | 2026-04-01 dormant | |
| 7 | 0xc6587b11a2209e46dfe3928b31c5514a8e33b784 | +119,692 | 39 | +403,127 | 2026-07-14 dormant | |
| 8 | 0x9ae8e924d922c02d6976f304c67fa2fdf691c2a8 | +97,123 | 61 | +42,865 | 2026-03-29 dormant | |
| 9 | 0x22e4248bdb066f65c9f11cd66cdd3719a28eef1c | +88,669 | 63 | +98,308 | 2026-08-31 | |
| 10 | 0x8ccccb677efd2eb45fb471ec847b49fce50af2da | +80,634 | 55 | +64,536 | 2026-04-27 dormant | |

With a copyable bet required in the last 30 days, places 6, 7, 8 and 10 go to
0x98d04f9eb52d08ef9697f6eb8d7cfe8d46e5f14a (+59,033, already followed),
0x206191d01c411a5b346d11a2df2d463a356b8ec9 (+42,864),
0xa6766cd5995896bd3515023b519132a83e3ea4c5 (+35,363) and
0x2b670a311561dcaf741d8155451774d3fa7fb814 (+34,754) -- 4 of 10 followed.

Two things the table shows that the ranking deliberately ignores. Some wallets
rank on money made outside what the bot copies: 0x853c37a9 made $48,571 of its
$353,223 on copyable bets, 0x6db983ff $20,809 of $249,095. And 0xc6587b11 made
$403,127 on copyable bets but gave most of it back elsewhere, on Fed-decision
futures. Ranking on copyable P&L alone was tested and lost badly (4.33%), so the
ranking stays on total P&L, but those wallets will supply fewer copyable dollars
than their rank suggests.

## Specification

The original specification, kept for the record. The two sections above say what
an honest re-test changes.

```
Universe      every wallet in the panel, excluding those flagged market-maker-like
              and those whose API history is <65% complete (the data API returns
              taker fills only, so maker-heavy wallets cannot be scored)

Ranking       total net P&L over the trailing 2-month window
              (identical to P&L-per-day within a fixed window -- same ordering)

Selection     top 10 wallets

Trade filter  copy only positions entered at a price between 0.30 and 0.90
              no minimum position size -- it makes no measurable difference

Sizing        proportional to the wallet's own capital at risk

Rebalance     re-rank every 2 months
```

## Walk-forward result

Superseded: the figures in this section use a ranking that could see unsettled
outcomes and a single re-rank schedule. See the correction at the top.

Five consecutive out-of-sample folds. Wallets are ranked on the window that just
ended and scored on the window that follows, which the ranking cannot have seen.

| fold | test window | strategy | whole panel | edge | ex best wallet | positions | capital |
|---|---|---:|---:|---:|---:|---:|---:|
| 1 | 2025-11-08 → 2026-01-08 | +5.25% | −0.56% | +5.81% | −7.92% | 764 | $2.17M |
| 2 | 2026-01-08 → 2026-03-10 | +3.77% | −4.12% | +7.89% | +1.91% | 1,081 | $8.56M |
| 3 | 2026-03-10 → 2026-05-10 | +11.23% | −4.80% | +16.03% | +8.42% | 620 | $2.34M |
| 4 | 2026-05-10 → 2026-07-10 | +13.81% | −0.24% | +14.05% | +11.04% | 714 | $4.29M |
| 5 | 2026-07-10 → 2026-09-09 | +18.15% | −1.51% | +19.66% | +10.96% | 572 | $2.99M |

**Pooled +9.01% on $20,346,735 of capital at risk. Net P&L +$1,834,236.
Mean fold +10.44%. Positive in 5 of 5 folds. Bootstrap 95% CI [+2.62%, +15.33%].**

The single most important row is `whole panel`: applying the same trade filter to
*everyone* loses money in every fold. The return is not a market tailwind that any
buyer would have caught — it comes from which wallets are selected.

## Why this is not the usual backtest illusion

Also measured on the single fold-boundary schedule with the leaky ranking, so the
levels below are too high. The direction survives: every structure in the six-phase
grid at the top made money in at least five of six phases with settled outcomes
only.

A search over enough configurations always produces a winner. The defence is the
distribution, not the winner. Across **738 configurations**, each walk-forward
validated over the same 5 folds:

| | |
|---|---:|
| pooled return positive | **651/738 (88%)** |
| beat the whole-panel baseline | **700/738 (95%)** |
| positive in all 5 folds | 199/738 (27%) |
| median configuration | **+6.04%** |
| p10 / p90 | −0.33% / +10.90% |

The median configuration makes money. Under selection noise the median sits at
zero and only the winner looks good, so the effect is in the space rather than in
the choice.

## What each knob is actually worth

Median pooled return across every viable configuration at that setting:

| knob | best | worst | reading |
|---|---|---|---|
| wallet count | 10 (+7.28%) / 15 (+7.22%) / 3 (+7.21%) | 30 (+3.77%) | concentration helps; past ~15 it decays |
| entry price band | 0.3–0.9 (+8.46%) | no filter (+4.62%), 0.2–0.8 (+4.45%) | excluding longshots and near-certainties roughly doubles it |
| minimum size | $0 (+6.32%) | $100 (+5.92%) | irrelevant, drop it |
| ranking metric | net P&L (+6.44%) | capital-weighted return (+4.37%) | rank on dollars made, not on rate of return |
| category | politics (+10.01%), other (+9.39%) | **sports (+0.20%)** | see the trap below |

**The category trap.** By median, politics and "other" look far better than
running all categories, and sports looks dead. But every category-filtered
configuration *fails* the robustness checks — 3 of 5 folds, and negative once its
best wallet is removed — because splitting by category leaves too little data per
fold. The category-agnostic version is the one that survives all five. Do not take
the category ranking as a filter recommendation; it is real but not yet
supportable at this sample size.

## What would make this stop working

- **Fold 1 is carried by one wallet** (ex-best −7.92%). Four of five folds survive
  removing their best wallet; the first does not.
- **The edge grows across folds** (+5.81% → +19.66%). That may be the V2 era being
  more exploitable, or it may be luck. Five folds cannot tell the difference.
- **Capacity is unmodelled and is the biggest threat.** The $20.3M above is *their*
  capital. Copying adds volume on top of orders that already moved the price, and
  the returns assume you get their fill price, which you would not at size. The
  strategy touches 572–1,081 positions per two-month fold, so per-position size is
  modest, but this needs a real impact model before any money moves.
- **Slippage tolerance.** Measured edge decay is 84–93% retention at +2 minutes,
  which is the good news — this is not a latency race:

  | edge kept | return |
  |---|---:|
  | 100% | +9.01% |
  | 93% | +8.38% |
  | 84% | +7.57% |
  | 75% | +6.76% |
  | 60% | +5.41% |
  | 50% | +4.51% |

  It stays positive even if you capture only half the edge.
- **The configuration space was explored on this data.** The 88%-positive
  distribution makes pure selection unlikely, but the specific parameters are
  in-sample. Confirm on data after 2026-09-09 before trusting the exact numbers.
- **Ten months, five folds.** That is not a long record.

## Honest summary

Earlier in this project the conclusion was that the top decile of wallets lands at
breakeven. That was correct *for equal-weighting across 189 wallets*. It was the
wrong strategy. Concentrating on 10 wallets, ranking them on dollars made rather
than on rate of return, and dropping the price extremes turns the same underlying
persistence into roughly **+9% per two-month fold before impact costs**, with the
whole-panel baseline negative throughout.

The signal is real. Whether it is bankable depends on capacity and on execution,
neither of which this project measured, and one of which — a venue a US resident
can actually trade on — was out of scope from the start.

## What has been tested against this spec, and rejected

Every change below was proposed as an improvement, tested on the same 5-fold
walk-forward, and **not adopted**. Recording them so they are not re-litigated.
Scripts named in brackets carry the full tables.

| change | result at N=10 | verdict |
|---|---|---|
| fewer wallets (N=1..8) | N=3 scores 9.40% but its CI spans zero and its ex-best return is 0.17% | worse — one wallet per fold carries it |
| more wallets (N=20, 25) | 4.78% / 3.89%, 4/5 folds, worst fold negative | worse — adds genuinely weaker traders |
| rank on in-band trades only | 4.33%, 4/5 folds, worst fold −11.84% | much worse |
| rank full book + require in-band activity | 8.12%, 5/5 | inside the noise |
| rank full book + cap "entries invisible" at 20% | 8.85%, 5/5, binds on 2 of 50 picks | inert |
| per-wallet entry bands | 8.90%, CI crosses zero | worse — see `sweep_per_wallet_band.py` |
| per-wallet bands, shrunk to data-rich wallets | 7.43% | worse |
| flat sizing (ignore their stake) | 0.40%, 3/5 folds, worst −5.34% | much worse |
| sqrt sizing | 4.00%, 5/5 | worse |
| log sizing | 0.87%, 2/5 folds | much worse |
| capped-at-5x-median sizing | 3.07%, 3/5 folds | worse |
| market-volume floor (spread proxy) | moves return <1pp at any threshold | no effect |
| raising `MIN_THEIR_STAKE` $50 → $800 | +0.6pp net while discarding 60% of trades | not worth it |

**Baseline: 9.01%, 5/5 folds, CI [+2.63%, +15.35%].** Only the moneyline
restriction beat it (see below); everything else was neutral or worse.

Sizing deserves its own note because the in-sample answer was the opposite of the
out-of-sample one. Mirroring their stake returns **10.66%** against 0.40% for
flat, with the best worst-fold of any policy. It concentrates hard -- the largest
position averages 9.8% of a fold and the book behaves like ~69 equal bets -- but
that concentration is where the return comes from. Their small trades are their
weak ones, and proportional sizing underweights them automatically. Details in
`sweep_sizing.py`.

The failures share one mechanism. Each change narrows the evidence a decision
rests on — to fewer wallets, to in-band trades only, to a tuned price range — and
the noise that introduces costs more than the precision gains. The band in
particular is not a compromise across ten different traders: it is the widest
defensible setting, and the width is what buys the sample size that makes the
result measurable at all.

### The one change that BEAT the baseline

Restricting the universe to moneyline markets -- ranking and scoring both --
outperforms copying everything, and is markedly more robust to N:

| N | everything | moneyline only |
|---|---|---|
| 5 | 8.44% | **11.99%** |
| 8 | 9.00% | **10.72%** |
| 10 | 9.01% | **10.06%** |
| 15 | 8.16% | **9.44%** |
| 20 | 4.78%, 4/5 folds, worst −3.36% | **8.01%, 5/5 folds, worst +2.41%** |

Every N is 5/5 folds positive under the restriction. The baseline breaks down
above N=15; the moneyline universe does not.

This inverts the in-sample reading. Measured on history, prop markets returned
+36.15% against +15.46% for moneyline and looked like the best part of the book.
Out of sample, removing them improves the result. Prop P&L is profitable in the
past and does not predict -- ranking wallets on it selects partly for luck, which
is why the effect shows up as instability at larger N rather than as a level
shift.

`SKIP_NICHE_PROPS` was adopted because the US venue forces it. This says it would
have been worth adopting anyway. The live config keeps props on major
competitions, so its true position is between the two columns above.

### A filter the walk-forward cannot score

Dropping the market-maker exclusion entirely moves the result from 10.66% to
10.95% -- i.e. not at all. That is not evidence it is unnecessary.

The walk-forward measures the wallets' own return per dollar. A market maker
earns the spread; a follower pays it. Execution cost is exactly what these folds
assume away, so the one thing the filter defends against is the one thing the
test cannot see.

What settles it is mechanical. Maker share predicts how much of a wallet is even
observable, since the data API reports only the taker side of a match:

| measured maker share | median entries invisible | p90 |
|---|---|---|
| pure taker <5% | 0.2% | 11.1% |
| 35-70% | 1.7% | 13.0% |
| market maker >70% | 7.0% | **76.3%** |

For the worst decile of makers three quarters of their entries never reach us.
The filter stays.

The corollary is worth stating because it saved effort: the heuristic's 12%
false-positive and 31% false-negative rates cannot be shown to cost anything in
this data, because the cost they create was never modelled. Precision work on
that flag is unmeasurable here, whatever its real-world value.

### Changes that WERE adopted

- **`MIN_THEIR_STAKE = $50`.** Supersedes the "no minimum position size" line in
  the spec above. Their smallest decile returns 5.76% against ~13% above it, and
  at 3% scale those mirror to a few cents.
- **`SKIP_NICHE_PROPS`.** The US venue lists every league but offers only the
  moneyline on niche competitions. Copying an over/under on the UAE league
  measures a trade that could never have been placed. Costs 0.17pp.

### Costs the walk-forward does not include

- **Slippage ~5% capital-weighted**, taking +17.28% gross to roughly +12.7% net
  on the 90-day window. Driven by the book spread (rho +0.81), not by latency
  (rho −0.13). See `analyze_slippage.py`.
- **Fees** are in `net_pnl` already.

## The "try everything" battery (2026-09-14)

Every test below keeps the live rule fixed except for the one thing being tested,
and decides it with nothing the scored fold could show. Scripts carry the full
tables. Unless marked, figures are on the fold-boundary schedule with the ranking
as every earlier sweep ran it -- the correction at the top explains why those
levels are too high; comparisons between rows are still like for like.

"Change" intervals resample whole wallets within folds (`sweep_common.py`), so a
change must help across wallets rather than inside one of them.

### Screening wallets for quality: every screen made it worse

Wallets still ranked by net P&L, but each had to pass a screen measured on the
ranking window to take one of the ten places (`sweep_filters_battery.py`).

| screen | return | change | beats live |
|---|---:|---:|---:|
| live rule | 10.66% | | |
| win rate >= 50% | 6.37% | -4.30pp | 2/5 |
| win rate >= 60% | 8.78% | -1.89pp | 3/5 |
| t-stat >= 1 | 2.66% | -8.00pp | 2/5 |
| t-stat >= 2 | 4.98% | -5.69pp | 1/5 |
| biggest win < 50% of gains | 6.35% | -4.32pp | 2/5 |
| biggest win < 25% of gains | 3.24% | -7.43pp | 1/5 |
| worst drawdown <= window P&L | 7.85% | -2.82pp | 2/5 |
| worst drawdown <= half window P&L | 5.05% | -5.61pp | 1/5 |
| profitable in 3+ of 4 sub-periods | 6.20% | -4.46pp | 1/5 |
| profitable in all 4 sub-periods | 3.78% | -6.88pp | 1/5 |
| profitable on the trades we copy | 10.64% | -0.02pp | 2/5 |
| holds 70%+ of positions to settlement | 9.21% | -1.45pp | 0/5 |
| trades out of 30%+ of positions | 9.03% | -1.64pp | 2/5 |
| moneyline >= 50% of their capital | 9.40% | -1.27pp | 1/5 |
| specialist (one competition >= 50%) | 8.28% | -2.38pp | 1/5 |
| generalist (no competition >= 50%) | 1.45% | -9.21pp | 2/5 |
| active in the window's last 7 days | 10.11% | -0.55pp | 2/5 |
| active in the window's last 14 days | 10.23% | -0.43pp | 2/5 |
| favourite bettor (avg entry >= 0.60) | 2.22% | -8.44pp | 1/5 |
| avg entry >= 0.45 | 10.57% | -0.09pp | 1/5 |
| profitable in the previous window too (folds 2-5) | 13.51% vs 11.29% | +2.22pp [-3.3, +8.1] | 3/4, half the capital |

Twenty screens, twenty non-improvements. The pattern is the finding: the wallets
that carry the return are lumpy -- concentrated, high-variance, with a few huge
wins -- and every screen for smoothness or consistency removes exactly them. The
same result appeared from the other side when ratio metrics lost to net P&L as a
ranking rule. Consistency within a two-month window is not what predicts here;
dollars made is. (A long track record is a different thing, and does predict --
see the lookback table at the top.)

### Structure

| change | result | verdict |
|---|---|---|
| re-rank every 30 / 14 / 7 days | 9.76% / -0.75% / -0.01% | frequent re-ranking destroys it |
| keep incumbents while in the top 20 | 11.14%, +0.47pp [-2.3, +3.0], 3/5 | inside the noise |
| minimum history 5 / 10 / 30 positions | 10.79% / 10.77% / 10.63% | no difference |
| minimum history 50 / 100 / 200 / 400 | 8.97% / -0.63% / -1.10% / -5.37% | very active wallets lose when copied |
| cap any wallet at 30% / 20% / 15% of capital | 10.76% / 11.16% / 11.24%, worst fold 1.03% / -2.60% / -4.37% | rejected: breaks the worst fold |
| two selected wallets already agree (top 10) | 22.37% on 103 positions, 10% of capital, worst fold -50% | too thin to use |
| top 10, plus ranks 11-20 when they join an existing bet | 10.59% | inert |
| re-tune the entry band on prior folds | 11.69%, band jumps between 0.10-0.70 and 0.40-0.90 | unstable, not adopted |

The per-wallet cap deserves a line. The largest wallet averages 57% of a fold's
copied capital, which is the concentration a cap is meant to fix -- but a cap
fixed from the ranking window cannot know which wallet will dominate the next
fold, so it mostly trims the wrong one.

Agreement looked strong when counted at the end of a fold (13.4% for two-wallet
agreement against 9.3% solo), but most of that is the first wallet into a bet,
which looks solo at the moment a live bot sees it (`sweep_consensus_live.py`).

### Trade timing and market type

Entry time relative to the scheduled start, on competitions where a market's
end_date is its start (NBA, NHL, soccer, NFL, college basketball; esports markets
settle before their end_date and are excluded):

| entered | n | capital | return | folds+ |
|---|---:|---:|---:|---:|
| more than 24h before | 40 | 1.6% | 45.16% | 5/5 |
| 6-24h before | 230 | 11.6% | 3.30% | 4/5 |
| 1-6h before | 221 | 14.1% | 2.70% | 4/5 |
| within the last hour | 167 | 11.5% | 15.55% | 5/5 |
| in play | 258 | 7.7% | 11.40% | 3/5 |
| no reliable start time | 1,972 | 53.5% | 12.15% | 5/5 |

Copying pre-game entries only: -0.06pp. The weak 1-24h middle is largely NBA and
NHL evening slates (NHL returned -42% in the 6-24h holding bucket,
`sweep_holding_by_comp.py`); it is a description, not a filter, because it was
found by looking.

Multi-outcome markets (a side in a three-way soccer market) returned 22.61%
against 7.30% for two-outcome markets; restricting to two-outcome markets costs
3.37pp.

### Price slices

Each five-cent entry slice on its own (`sweep_band_nested.py`): 0.80-0.85 and
0.85-0.90 are positive in every fold (+9.6%, +11.5%). The slices below 0.40 swing
between -97% and +220% from fold to fold on 7-53 positions each -- noise at this
sample. The band's upper edge is doing real work; its lower edge is a guess.
