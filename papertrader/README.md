# Paper-trading monitor

Follows the 10 wallets selected by the validated strategy, mirrors their trades
into a simulated ledger, and reports to Telegram.

**Paper only.** This process places no orders, signs nothing, and holds no keys.
It makes read-only calls to Polymarket's public API and one outbound call to
Telegram. There is no code path here that can move money.

## What it does

| event | you get |
|---|---|
| a followed wallet opens a position inside the entry band | 🟢 push with market, outcome, price, your mirrored stake, their stake |
| they add to a position | ➕ push with the new position total |
| they sell out | ✅ / ❌ push with realised P&L |
| the market resolves | 🎉 / 💀 push with win/loss, P&L, and running total |
| every day at 23:00 local | 📊 digest: today's P&L, lifetime P&L, win rate, per-wallet P&L and win rate for the day and all time, best/worst, oldest open positions |
| polling breaks for 10 cycles | ⚠️ degraded alert, then a recovery notice |

That last one matters: without it, an outage looks exactly like a quiet day.

## Strategy being paper-traded

From `../STRATEGY.md` ("What survived honest testing"), re-tested with rankings
that count only settled outcomes, across six re-ranking schedules:

```
rank wallets by net P&L over the trailing 180 days, settled outcomes only,
  excluding market-maker-like wallets
take the top 10
copy only moneyline entries priced 0.30 - 0.90, their stake >= $50
bench a wallet after 2 straight losses on its own bets, until one of them wins
skip competitions the ten wallets lost money on over the ranking window
copy only markets scheduled to settle within 7 days
size proportionally to their stake, capped per trade
re-rank every ~2 months
```

Measured that way these rules averaged 14.0% per 61 days on the wallets' own
capital, against 5.8% for the earlier 61-day ranking without the two skip rules.
At the bot's own sizing, after the slippage it has measured, that is roughly
+$1,900 against -$1,100 every 61 days. The earlier +9.01% headline was inflated;
STRATEGY.md explains how.

The bench needs each wallet's own results, including trades the bot did not
copy, so every copyable position a followed wallet opens is tracked to
settlement in the `shadow` table. A wallet being benched or coming back is a
Telegram message (🧊 / 🔥), and the daily report lists both rules' effect.

## Deploy

Assumes Debian/Ubuntu with Python 3.11+.

**1. Create the user and directory**

```bash
sudo useradd --system --home /opt/papertrader --shell /usr/sbin/nologin papertrader
sudo mkdir -p /opt/papertrader
```

**2. Copy the code up** (from your machine, in `polymarket-research/`)

```bash
rsync -av --exclude data --exclude logs --exclude .env papertrader/ YOU@VPS:/tmp/papertrader/
```

then on the VPS:

```bash
sudo cp -r /tmp/papertrader/. /opt/papertrader/
sudo mkdir -p /opt/papertrader/data /opt/papertrader/logs
```

**3. Virtualenv**

```bash
cd /opt/papertrader
sudo python3 -m venv venv
sudo ./venv/bin/pip install -r requirements.txt
```

**4. Telegram credentials**

- Message [@BotFather](https://t.me/BotFather) → `/newbot` → copy the token.
- Message your new bot once (anything), then open
  `https://api.telegram.org/bot<TOKEN>/getUpdates` and read
  `result[0].message.chat.id`.

```bash
sudo cp /opt/papertrader/.env.example /opt/papertrader/.env
sudo nano /opt/papertrader/.env          # paste token + chat id
sudo chown -R papertrader:papertrader /opt/papertrader
sudo chmod 600 /opt/papertrader/.env
```

**5. Smoke test before installing the service**

```bash
sudo -u papertrader /opt/papertrader/venv/bin/python /opt/papertrader/bot.py --once
sudo -u papertrader /opt/papertrader/venv/bin/python /opt/papertrader/bot.py --report
```

The second command should put a report in your Telegram immediately. If it does
not, fix that before going further — a silent bot is worse than no bot.

**6. Install and start**

```bash
sudo cp /opt/papertrader/deploy/papertrader.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now papertrader
sudo systemctl status papertrader
journalctl -u papertrader -f
```

## Operating it

```bash
python bot.py --status      # current ledger state, no notifications
python bot.py --report      # send the daily digest right now
python bot.py --once        # one poll cycle then exit
sudo systemctl restart papertrader
```

Tuning lives in `.env` and takes effect on restart:

- `PAPER_SCALE` (default `0.01`) — mirror 1% of their stake
- `PAPER_MAX_PER_TRADE` (default `250`) — per-trade cap in USD
- `POLL_SECONDS` (default `60`)
- `NOTIFY_MIN_STAKE` — raise it if small positions are noisy
- `NOTIFY_ON_OPEN=0` — keep only the settle notifications and the daily report


### Wallet names

Notifications and the report show the wallet's Polymarket display name rather
than its address. Names come from the `name` field on the trades feed, are
cached in `wallet_names`, and are refreshed at startup and whenever the wallet
list reloads. A wallet that never set a name -- or whose "name" is the
auto-assigned `<address>-<epoch>` placeholder -- falls back to the truncated
address. Nine of the ten currently followed wallets have real names.


### Measured slippage

The ledger books every mirrored entry at the **whale's** fill price, because
that is what the walk-forward measured. That is not what a follower would pay:
the bot is up to `POLL_SECONDS` behind them and has to cross the spread.

So at the moment of copying, the bot reads the order book and records the price
it could actually have transacted at (best ask when following a buy, best bid
when following a sell), along with the depth resting there and how many seconds
behind the whale it was. The daily report turns that into a share shortfall --
committing the same dollars at a worse price buys proportionally fewer shares,
and since payout is linear in shares, a 2% shortfall scales every winning payout
by 0.98.

Alongside the booked ledger the bot keeps a second, slippage-adjusted one. Same
trades, same dollars committed, same exits -- the only differences are how many
shares those dollars actually bought and what those shares could actually have
been sold for. The report shows both, so the headline P&L stays comparable with
the backtest and the adjusted figure is what you could have earned.

Three exit routes, three treatments:

| exit | slippage |
|---|---|
| resolution (~88% of positions) | none -- a winning share redeems at exactly $1.00, no book to cross |
| taker sell seen in the trades feed | sold at the bid quoted when the fill was copied |
| reconciliation-detected exit | sold at the bid read the moment the exit is noticed, not at `curPrice` |

That last one matters: `curPrice` is a valuation, not an executable price, so
booking an exit there assumes a buyer at the midpoint.

A useful property falls out of this: on a **losing** position the adjusted P&L
equals the booked one exactly. Slippage buys you fewer shares, but worthless
shares are worthless at any count, so you lose the same dollars either way. The
cost of slippage lands entirely on the winners.

Slippage can be negative -- sometimes the book moves in your favour -- and the
report counts both directions. Anything unmeasured (a fill with no quote, a
position opened before tracking began) is counted at zero slippage, so the
reported cost is always a floor, never an overstatement.

The measurement only works forward. A book read tomorrow says nothing about what
was resting today, so a fill copied without a quote is a permanent hole. Fills
seen more than `QUOTE_MAX_LAG` seconds late (the first-run history replay) are
left unquoted rather than priced against a stale book.

## Rebalancing — automatic

The strategy is a *rolling* ranking. A frozen list of 10 decays into exactly the
stale leaderboard this project was built to avoid, so the bot rebuilds the list
itself every `REBALANCE_DAYS` (default 61).

It does this without needing the 20 GB research database. `rebalance.py`
reconstructs only what the ranking requires, scoped to the trailing window:

1. Page every market that resolved in the window above a $5,000 volume floor,
   giving a resolution map (~106k markets, ~1,000 requests, ~4 min).
2. Sample 2,500 of those markets and pull their trades to discover who is active
   and how much capital each wallet deployed.
3. Keep the top 1,500 candidates **by capital deployed**. This screen is the
   reason the whole thing is affordable, and it was validated against the real
   data: ranking wallets by capital, all 10 of the true top-10-by-P&L sat within
   the top 821, so 1,500 has comfortable margin.
4. Pull those wallets' fills, rebuild positions, score them against the
   resolution map.
5. Drop market-maker-like wallets, rank by net P&L, take the top 10.

Roughly 30–45 minutes. It runs as a **subprocess** so it cannot stall the poll
loop or take the ledger down with it, and it is **resumable** — an interrupted
run continues from its last completed stage rather than starting over.

You get a Telegram message when it starts, and another when it finishes listing
the new top 10, which wallets are new (🆕), and which were dropped.

**Positions in dropped wallets are left alone.** You are already in those trades;
they settle normally. Only new copying stops. The bot hot-reloads `wallets.json`
without a restart.

Safety behaviour worth knowing:

- It **never fires on a fresh install** — a new box seeds the clock rather than
  rebalancing in its first minute.
- It only starts at `REBALANCE_HOUR` (default 04:00 local) so a 45-minute job
  can never overlap the daily report.
- If fewer than 10 eligible wallets come out, it **keeps the existing list** and
  tells you, rather than following a short list.
- An empty or malformed `wallets.json` is **rejected** and the previous list
  stays live, so a bad write cannot silently disable the bot.
- Every rebalance backs up the previous list to `wallets_history/`, so rolling
  back is a file copy.

### Running it by hand

```bash
python rebalance.py --dry-run      # compute and print, change nothing
python rebalance.py --apply        # write wallets.json and notify
python rebalance.py --fresh --dry-run   # discard a partial run and start over
```

### Driving it from systemd instead

Set `AUTO_REBALANCE=0` in `.env`, then:

```bash
sudo cp deploy/papertrader-rebalance.{service,timer} /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now papertrader-rebalance.timer
systemctl list-timers papertrader-rebalance
```

Do not enable both — the bot's own scheduler and the timer would start two
rebalances at once.

### The older, more accurate path

`rerank.py` ranks against the full research database rather than the VPS-scoped
reconstruction. It sees the complete panel instead of a capital-screened
candidate pool, so it is the better ranking when you have a freshly collected
database to hand:

```bash
python rerank.py --research-db ../data/polymarket.db            # dry run
python rerank.py --research-db ../data/polymarket.db --apply
```

It warns if the newest position in that database is more than a week old,
because ranking on stale data re-picks whoever was winning months ago. This is
also the universe the strategy was re-tested on.

Both paths rank on `REBALANCE_LOOKBACK_DAYS` (default 180) of settled outcomes
only, and both write `skip_competitions.json` next to `wallets.json`. A running
bot reloads both files on its own and says so in Telegram.

## Things worth knowing

- **The data API returns taker fills only.** For copying this is the right half —
  a resting maker order is not something a follower could act on anyway — but it
  means you see the aggressive side of these wallets, not everything they do.
- **First run seeds a 6-hour lookback** rather than replaying months of history,
  so startup does not fire hundreds of alerts for trades that already resolved.
- **Resolution is only scored on a clean binary outcome.** A 50/50 split
  resolution is left open rather than being booked as a win or a loss.
- **Sizing is proportional, not flat.** That is what the backtest measured. Flat
  sizing is a materially different strategy with a worse capacity profile.
- **No slippage or market impact is modelled.** Paper fills assume you got their
  price. Live, you would not at size — this is the single biggest gap between
  these numbers and reality, and it is why this is paper trading.
- The ledger survives restarts; watermarks per wallet mean no replayed or missed
  fills across a restart.

## Files

```
bot.py                 main loop, notification formatting
config.py              all tunables, reads .env
rerank.py              regenerate wallets.json and the skip list from the research database
wallets.json           the 10 wallets currently followed
skip_competitions.json competitions the current list lost money on; written at each ranking
pmpaper/ledger.py      paper position accounting (mirrors the research pipeline)
pmpaper/poller.py      fill fetching, watermarks, resolution checks
pmpaper/streak.py      the losing-streak bench and the shadow ledger it reads
pmpaper/competitions.py  the competition skip list
pmpaper/names.py       wallet display names, scraped off the trades feed
pmpaper/quotes.py      order-book quotes at copy time, for slippage measurement
pmpaper/report.py      the daily digest
pmpaper/notify.py      Telegram delivery
deploy/                systemd unit
data/paper.db          the ledger (SQLite, back this up)
```
