# Step 0 — Data access verification

Probed live on 2026-09-08. Nothing below is from documentation alone; every
claim was checked against a live response. Where docs and live behaviour
disagreed, live behaviour is recorded and the disagreement noted.

## Verdict

Every field the pipeline requires is obtainable. Two are degraded rather than
missing, and both change the design:

1. **Maker/taker is available exactly, but not cheaply at panel scale.**
2. **The +5s edge-decay lag is below the resolution of any available price source.**

One finding is not about field availability but invalidates the gate as
specified, and matters more than either of the above:

3. **The platform changed underneath the study window.** Polymarket cut over to
   CLOB V2 on 2026-04-28 — new contracts, new collateral token, and a fee
   schedule that did not previously apply. This lands inside period B.

---

## 1. What each source actually provides

### Gamma API — markets and resolution — WORKS

`GET gamma-api.polymarket.com/markets` and `/markets/keyset`.

Resolution outcome and resolution timestamp are both present and near-complete.
Sampled 600 markets that closed inside the window:

| field | coverage |
|---|---|
| `closedTime` | 600/600 (100%) |
| `umaEndDate` | 600/600 (100%) |
| `outcomePrices` clean binary (`["0","1"]` / `["1","0"]`) | 599/600 (99.8%) |
| ambiguous / split resolution | 1/600 (0.2%) |

`closedTime` and `umaEndDate` agreed on every market checked; either serves as
the resolution timestamp. Note `endDate` is the *nominal* deadline and is often
years later than actual resolution — one market resolved 2026-08-08 carried
`endDate` 2029-01-19. Using `endDate` as the resolution time would be wrong.

Pagination: offset paging dies at ~40k with `offset too large, use
/markets/keyset`. Keyset paging works, `limit` capped at 100. Date filtering via
`end_date_min` / `end_date_max` works.

**Fee schedule is exposed per market**, which is what the fee-adjusted P&L needs:

```
feeSchedule = {'exponent': 1, 'rate': 0.04, 'takerOnly': True, 'rebateRate': 0.25}
feeType     = 'politics_fees'   feesEnabled = True
takerBaseFee = 1000             makerBaseFee = 1000
```

Fees are per-market and vary by `feeType`, so there is no single global rate to
subtract. The config reads it per market rather than hardcoding.

### Data API — fills per wallet — WORKS, WITH A HARD CEILING

`GET data-api.polymarket.com/trades?user=<wallet>` returns, per fill:
`timestamp`, `conditionId` (market), `asset` (token id), `outcome`, `side`,
`size`, `price`, `transactionHash`, plus profile fields.

That covers every field you asked for **except maker/taker**, which does not
appear anywhere in the response.

Two limits, both verified rather than assumed:

- `limit` works up to 1000. `offset` caps at 10,000 —
  `offset=20000` returns `{"error": "max historical trades offset of 10000 exceeded"}`.
- **There is no working time filter.** `from`, `startTs`, `before`, and `after`
  all returned byte-identical responses, which is only consistent with the
  parameter being ignored. `market=<conditionId>` *does* filter correctly.

Consequence: **at most the 10,000 most recent fills per wallet**, with no way to
page backwards in time. For a genuinely active wallet that is not 12 months.
One wallet in the sample did 1,000 fills in 3h20m; 10,000 fills covers about a
day and a half of its history.

The docs say `limit` is capped at 500 and `offset` at 1,000 (changelog
2025-08-26). Live behaviour is 1000/10000. Trusting the doc would have
needlessly quartered throughput.

`GET /positions` additionally exposes a reconstructed position view with
`avgPrice`, `initialValue`, `grossInitialValue`, `entryFeesUsdc`, `realizedPnl`,
`percentRealizedPnl`, `totalBought`, `curPrice`. Useful as a cross-check on
independently reconstructed positions, but it is a *current* snapshot, not
history.

### CLOB API — price history — WORKS, TOO COARSE FOR SHORT LAGS

`GET clob.polymarket.com/prices-history?market=<tokenId>&interval=&fidelity=1`
returns `{t, p}` points. Measured actual spacing at the finest setting:

```
points 60 | min gap 0s | median gap 60s | max gap 75s
```

`interval=1m` is rejected outright: `minimum 'fidelity' for '1m' range is 10`.

So the effective resolution is ~60 seconds. **+5s and +30s cannot be read from
this endpoint.** `GET /trades` on the CLOB requires an API key and covers only
your own trades, so it is not a substitute.

### Goldsky subgraph — DEAD

The orderbook subgraph everyone's older code points at now returns:

> This Polymarket subgraph endpoint is paused and deprecated following
> Polymarket's migration to V2 — the data is stale and incorrect. Stop using it.

Both `polymarket-orderbook-resync` and `activity-subgraph` return this. The
replacement, Goldsky Edge Data API, is **paid** — it answers with an x402
payment-required challenge (~$0.005 per 500 requests, prepaid in USDC) and
exposes only `/polymarket/activity`, `/balances`, `/positions`. No fills
endpoint with maker/taker. Not worth paying for; the chain has more.

### Polygon on-chain — fills with maker/taker — WORKS, THIS IS THE GOOD SOURCE

This is where maker/taker actually lives.

The V2 exchange (`0xe111180000d2663c0091e4f400237545b87b996b`) emits:

```solidity
OrderFilled(bytes32 orderHash, address maker, address taker, uint8 side,
            uint256 tokenId, uint256 makerAmountFilled, uint256 takerAmountFilled,
            uint256 fee, bytes32 builder, bytes32 metadata)
OrdersMatched(bytes32 takerOrderHash, address takerOrderMaker, uint8 side, ...)
FeeCharged(address receiver, uint256 amount)
```

All three topic hashes were computed from the signatures and matched the topics
observed on chain exactly.

**`maker` and `taker` are both indexed** (topics[2] and topics[3]). That means a
single wallet's fills can be pulled by topic filter without scanning every log —
which is what makes any of this affordable.

**The maker/taker discriminator is exact, not a proxy.** Decoding one real
21-fill match transaction:

- 20 rows with `maker = <a distinct wallet>`, `taker = 0x48ac40…`, `fee = 0`
- 1 row with `maker = 0x48ac40…`, `taker = 0xe11118…` *(the exchange contract
  itself)*, `fee = 0.719560`
- `OrdersMatched.takerOrderMaker = 0x48ac40…`

So: the row whose `taker` field is the exchange address is the taker's own
aggregate row, and every other row in the transaction is a maker fill. Two
independent signals agree — the sentinel address and `OrdersMatched` — and the
fee lands on the taker, matching `takerOnly: True` in the fee schedule. The `fee`
field is per-row in native units, so realized fees are read rather than modelled.

(A handful of maker rows do carry a small nonzero fee. Because `fee` is read
per-row this needs no assumption either way.)

You also asked for a proxy in case maker/taker was underivable. **No proxy is
needed.** The weak proxies — inferring from `entryFeesUsdc > 0`, or from
crossing the spread — are both strictly worse and both break across the V1/V2
boundary, since V1 charged fees to makers too (observed: a V1 maker row with
`fee = 847457`). They are not used.

---

## 2. Contract coverage across the window

The window spans a contract migration, so two different event schemas are
needed. Verified by probing each contract at four points in the year:

| contract | Sep 2025 | Feb 2026 | May 2026 | Sep 2026 |
|---|---|---|---|---|
| V1 `0x4bfb41…` (V1 sig) | 2,740 | 13,173 | 0 | 0 |
| V1 negRisk `0xc5d563…` (V1 sig) | 755 | 1,635 | 0 | 0 |
| V2 `0xe11118…` (V2 sig) | 0 | 0 | 9,300 | 5,995 |

*(log counts per 100 blocks)*

The V1 and V2 `OrderFilled` layouts differ — V1 has 5 data words
(`makerAssetId`, `takerAssetId`, `makerAmountFilled`, `takerAmountFilled`,
`fee`) and encodes direction via `makerAssetId == 0`; V2 has 7 and an explicit
`side` field. Both decoders were tested against live logs and produce sane
prices (V1 sample 0.5900, V2 sample 0.5700).

Block boundaries, found by binary search on block timestamps:

| marker | block |
|---|---|
| window start 2025-09-08 | 76,184,302 |
| period A/B split 2026-03-08 | 83,903,984 |
| **V2 cutover 2026-04-28** | **86,107,178** |
| window end 2026-09-08 | 93,413,711 |

17,229,409 blocks total, ~48,163 blocks/day.

---

## 3. RPC access — and one silent-corruption hazard

Archive depth is required (the window starts 17.2M blocks back). Most free RPCs
cannot do it:

| endpoint | result |
|---|---|
| `polygon.gateway.tenderly.co` | **full archive**, topic filters work, ~5.2 req/s |
| `polygon.drpc.org` | **full archive**, hard 10,000-block range cap (errors cleanly) |
| `polygon-bor-rpc.publicnode.com` | blocks back to 2024, but **logs pruned** — `eth_getLogs` fails at any depth |
| `polygon-rpc.com` | 403, tenant disabled |
| `rpc.ankr.com/polygon` | requires API key |
| `1rpc.io/matic` | 50-block range cap, unusable |

`eth_getTransactionReceipt` works at archive depth, confirmed on a block-78.4M
transaction.

**The hazard:** Tenderly does not enforce a block-range limit — it silently
returns wrong results instead. Same filter, same endpoint:

```
range =   100,000 blocks ->  9,031 logs
range = 1,000,000 blocks ->     49 logs      <-- superset, fewer rows
ground truth (10 x 100k chunks) -> 72,207 logs
```

The 1M-block request returned data from only the last ~460 blocks of the range,
**with no error**. A collector that trusted it would build a panel missing 99.9%
of its fills and show no sign of trouble. The config caps ranges at 10,000
(drpc's ceiling, which errors loudly) and asserts that each response's returned
block span covers the requested span.

---

## 4. What this costs, and what it rules out

Total platform volume is the binding constraint. At ~60 `OrderFilled` per block
over 17.2M blocks, the year holds **roughly 1.05 billion fill events** — driven
largely by 5-minute crypto up/down markets. A full-panel on-chain scan is off
the table; it is not a rate-limit problem, it is a volume problem.

What that leaves:

| task | method | cost |
|---|---|---|
| unbiased wallet discovery | uniform on-chain block sampling (not the leaderboard) | ~400 windows, one-off |
| panel fill history (1000s of wallets) | data-api `/trades` | ~10 req/wallet, **capped at 10k fills** |
| exact maker/taker + fees (shortlist) | topic-filtered `eth_getLogs` | ~1,700 req/wallet ≈ 7 min/wallet |
| maker % at panel scale | sample 40 txs/wallet, read receipts | ~40 req/wallet, binomial CI reported |
| resolution outcomes | Gamma keyset | ~1 req/100 markets |

Per-wallet full-year on-chain history is ~1,700 requests because the cost is per
*block range*, not per result — a selective filter still has to walk the window
in 10k-block steps. That is affordable for a shortlist of tens of wallets and
not for thousands.

---

## 5. The three things that change the plan

### 5.1 The V2 migration sits inside period B

This is the one that matters. Period A (2025-09-08 → 2026-03-08) is entirely
V1. Period B (2026-03-08 → 2026-09-08) is V1 for its first 51 days and V2 for
the remaining 133.

Across that line the collateral token changed (USDC.e → pUSD), every open order
was wiped, the order struct and signing domain changed, and a taker fee schedule
came into force where the economics had been materially different before.

So the gate as specified would be measuring "does period A skill predict period B
skill" *confounded with* "did this wallet survive and adapt to a platform
migration." A null result would be uninterpretable — you could not tell absence
of skill from a regime change breaking the mapping. A positive result would be
just as suspect, since adaptation to V2 is itself persistent across period B.

This is a design problem, not a data problem, and it needs a decision from you.
Options, in the order I'd rank them:

- **Shift the window** so A and B sit entirely inside the V2 era. V2 has been
  live 133 days, so this buys two ~66-day periods. Cleanest read, much less data,
  and short periods make the t-stats weak.
- **Split at the cutover instead of the midpoint**: A = V1 era, B = V2 era. The
  regime change becomes the deliberate boundary rather than a contaminant, and
  the question sharpens into "does pre-migration skill survive the migration" —
  arguably the more useful question for you, since you would be copying wallets
  in the V2 world.
- **Keep the 6/6 split and report the confound** loudly. I do not recommend it.

### 5.2 The 10,000-fill ceiling biases the panel toward low-frequency wallets

data-api gives at most 10,000 recent fills per wallet with no way to page back.
For high-frequency wallets that truncates to days, so their period A history is
simply unavailable from that source — and period A is what the gate ranks on.

Left uncorrected this silently drops the most active wallets from the gate,
which is its own survivorship problem, in the opposite direction from the
leaderboard bias you were trying to avoid.

The fix is to pull period A history on-chain for any wallet that hits the cap.
That is the ~1,700-requests-per-wallet path, so it bounds how many high-frequency
wallets the panel can hold. A defensible compromise: take the full panel from
data-api, flag every capped wallet, and backfill on-chain for as many as the
budget allows — reporting exactly how many were backfilled and how many were
dropped, so the coverage gap is visible in the output rather than hidden.

### 5.3 +5s edge decay is not measurable

Price sources and their real resolution:

- `prices-history`: median gap **60s**
- the fill stream itself: median inter-trade gap **~14s** on an *active* market,
  much worse on illiquid ones

There is no order-book snapshot history, so there is no way to know the price 5
seconds after a fill on a market that did not trade in those 5 seconds.

+30s, +2min and +10min are measurable from the fill stream, with the caveat that
even +30s will be a gap on thin markets. I plan to compute the lags you asked
for, report +5s as not measurable rather than interpolating a number into it, and
report per-lag coverage so a thin-market result is not mistaken for a real one.

---

## 6. Reproducing this

Constants live in `config.py`, annotated with what was verified and what must not
be changed without re-verification (particularly `RPC_MAX_BLOCK_SPAN` — see the
truncation hazard above).

---

## 7. Fee formula — derived empirically, and a correction

Added after the initial verification, because the first implementation was wrong
and the error was material.

The Gamma market object exposes `feeSchedule {rate, exponent, takerOnly,
rebateRate}` and `feeType`. What it does **not** state is the formula. The
obvious reading — `rate * min(p, 1-p) * size` — is incorrect. Comparing actual
on-chain `OrderFilled.fee` values against candidate models:

| feeType | rate | p | size | actual fee | `r·p(1-p)·s` | error |
|---|---:|---:|---:|---:|---:|---:|
| crypto_fees_v2 | 0.07 | 0.82 | 5.000 | 0.051660 | 0.051660 | 1e-17 |
| sports_fees_v3 | 0.05 | 0.60 | 12.500 | 0.150000 | 0.150000 | 0 |
| sports_fees_v3 | 0.05 | 0.12 | 10.220 | 0.053960 | 0.053962 | 2e-6 |
| crypto_fees_v2 | 0.07 | 0.82 | 20.537 | 0.212180 | 0.212188 | 8e-6 |

So the fee is **`rate · p · (1−p) · size`**. The `min(p, 1−p)` form overstates
fees by a factor of `1/max(p, 1−p)` — up to 2× at p = 0.5.

Maker/taker behaviour is exactly as `takerOnly` claims. In the sample: 8 maker
rows, all zero fee; 6 taker rows, all nonzero. Independently, 776 of 2,166
recent fills carried a fee (35.8%), against a measured platform taker share of
36.7%.

Two limits on this:

- **The exponent is unverified.** Every schedule that could be checked live had
  `exponent = 1`. About half the fee-bearing markets in the sample carry
  `exponent = 2` (`crypto_15_min`, rate 0.25) and none were active to test
  against, so where the exponent sits in the formula is a guess for those
  markets. Positions touching them are labelled `exponent_unverified` rather
  than being presented at the same confidence as the rest.
- **The current schedule does not describe historical V1 fees.** V1-era fills
  pay roughly `0.1 · (1−p) · size`, a different formula. This matters for
  interpretation: "profit after the current fee schedule" is a **counterfactual**
  — what these traders would net under today's fees — not a reconstruction of
  what they actually paid. That is what the brief asked for, and it is the more
  useful quantity for deciding whether to follow someone today, but it is not
  the same thing as their historical net P&L. Where a real fee exists on chain,
  it is stored alongside.

---

## 8. The data API returns TAKER fills only

The most consequential finding of the build, and it is not documented anywhere.

`GET data-api.polymarket.com/trades?user=<wallet>` does not return a wallet's
trades. It returns the trades in which that wallet **took** liquidity. Maker
fills — resting orders that got hit — are absent.

### Evidence

Reconciling 60 randomly sampled API rows against their own transaction receipts:
54 matched a chain fill, and **54 of 54 were taker fills**. Zero maker. Against a
platform-wide maker share of 63.3% measured from uniform block sampling.

That alone could be explained by panel wallets happening to be takers, so the
decisive test used a single wallet known to make heavily, comparing chain and
API over the *identical* time span (blocks resolved by binary search on
timestamps, not interpolation):

| | on chain | present in API |
|---|---:|---:|
| taker transactions | 80 | **80 (100%)** |
| maker transactions | 1,090 | 80 (7%) |

The 80 maker transactions that do appear are transactions that also contain one
of that wallet's taker fills — the transaction is visible, the maker fill inside
it is not. Independently, 30 of 30 API rows sampled for that wallet classified as
taker when their receipts were decoded.

In that window the wallet made 1,215 fills and took 80. The API shows the 80.

### What this breaks

1. **Maker % can never come from API data.** It would be 0 by construction. It
   comes from on-chain block sampling or sampled receipts, and nothing else.
2. **A wallet's reconstructed history is complete only in proportion to how often
   it takes.** For a wallet that makes 94% of the time, entry prices, sizes,
   holding periods and P&L built from API fills describe 6% of its activity, and
   not a random 6% — the passive half is exactly what is missing.
3. **It explains the off-book positions.** Positions showing more shares sold
   than bought are largely maker-side acquisitions that were never visible.
4. **A naive leaderboard-following bot inherits this silently.** Anything built
   on `/trades` sees only the aggressive half of every wallet it follows.

### What was done about it

The panel is restricted to **taker-dominant wallets** — maker share below 0.35,
measured from the unbiased on-chain sample, so at least 65% of each wallet's
activity is visible. `api_completeness = 1 - maker_share` is stored per wallet
and wallets below the floor are dropped and counted rather than quietly kept.

This is a data necessity, but it is also the correct scope. A market maker's edge
is not copyable in the first place: by the time their resting order is hit, they
are already quoting the other side. The wallets excluded here are wallets that
could not have been followed anyway.
