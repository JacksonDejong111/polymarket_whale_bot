# Why auto-rebalance ships turned off

Short version: the on-box rebalance ranks a **wider universe** than the one the
+9.01% result was validated on, and picks entirely different wallets. Probably
better ones. But "probably better" is not "validated", and a bot that silently
swaps a tested selection for an untested one on day 61 is not something to leave
running unattended.

## What happened

`rebalance.py` was run on the **same 61-day window** the research pipeline used,
to check the two agree. They do not:

| | research pipeline | on-box rebalance |
|---|---|---|
| universe ranked | 5,998-wallet panel | 93,567 discovered, top 1,500 by capital scored |
| #1 wallet | +$295,379 on $748k | **+$1,232,359 on $5.77M** |
| overlap of the two top-10 lists | — | **0 of 10** |

Not one of the on-box picks appears in the research panel.

## Why the two disagree

The on-box picks are not junk. Their measured maker share is **0.00** — pure
takers, no market making — and two-sided activity is near zero. They are large
directional traders, exactly the kind the strategy is meant to find.

The research panel simply never saw them:

- 7 of the 10 *were* seen by block discovery, but 6 of those had `fills_seen ≥ 14`
- that threshold was the **API-cap band**: wallets so active that the data API's
  10,000-fill ceiling could not return their full history
- those 18,701 wallets were routed to a backfill queue and **the backfill never
  ran** — the overnight session died and it was never picked up

So the panel that produced the +9.01% figure systematically excluded the
platform's largest and most profitable traders. That does not make the +9.01%
wrong — the walk-forward was honest *within that panel*, and the panel was
survivorship-free — but the panel is a restricted universe, and it is restricted
in precisely the direction of "the biggest winners".

## What this does and does not invalidate

**Still holds.** The persistence finding (ρ ≈ 0.27, p < 1e-15), that ranking on
net P&L beats ranking on rate of return, that the 0.30–0.90 entry band roughly
doubles returns, that ~10 wallets beats 30, and that the whole-panel baseline was
negative in every fold. Those were measured out-of-sample and none of them depend
on which slice of the platform the panel covered.

**Now uncertain.** That the specific +9.01% number transfers to a universe that
includes whales. It might be higher — these wallets are more profitable. It might
be lower, for a reason that matters more than it looks:

**Capacity.** A wallet placing $148,000 per position is moving the book itself.
You would be arriving behind that, into a price its own order just made worse.
The edge-decay work said latency is not the constraint, but it measured the
*market's* drift after a fill, not the impact of a copier adding size on top. The
smaller wallets in the research panel are, on that argument, easier to copy even
if they earn less.

## Your options

**1. Leave it off (the default).** The bot follows the validated list forever.
Simple, and the selection decays — which is exactly the failure this project was
built to diagnose. Fine for a few months of paper trading; not fine indefinitely.

**2. Rebalance by hand against a refreshed research database.**

```bash
python rerank.py --research-db /path/to/polymarket.db --apply
```

Keeps the validated universe. Requires re-collecting the research database
(hours), and inherits the same blind spot.

**3. Validate the wide universe, then turn auto-rebalance on.** The honest fix.
Re-run the walk-forward using capital-screened discovery per fold instead of the
fixed panel, and see whether +9.01% survives. Most of the machinery already
exists in `rebalance.py`; it needs running once per fold rather than once.

**4. Turn it on anyway.** Defensible — the wide universe is a superset and the
picks look like better traders on every measure available. Just do it knowingly:

```
AUTO_REBALANCE=1
```

## Recommendation

Option 1 while you paper-trade, then option 3 before any real money. Two months
of paper trading on the validated list gives you live evidence about the thing
the backtest cannot tell you — whether these fills are reachable at a price close
to theirs — and that question has to be answered before the choice of universe
even matters.
