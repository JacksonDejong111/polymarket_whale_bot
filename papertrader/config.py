"""Single config file for the paper-trading monitor.

PAPER TRADING ONLY. Nothing in this package signs a transaction, places an order,
or holds a key. It reads public data and keeps a simulated ledger.
"""

import json
import os
from pathlib import Path

ROOT = Path(__file__).parent


def _load_dotenv():
    """Read .env next to this file, without adding a dependency.

    systemd supplies the environment through EnvironmentFile, so this matters
    only for running the bot by hand. Real environment variables always win, so
    a stale .env cannot silently override what the service was started with.
    """
    p = ROOT / ".env"
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


_load_dotenv()


def _env(name, default=None, cast=str):
    v = os.environ.get(name)
    if v is None or v == "":
        return default
    return cast(v)


# ----------------------------------------------------------------- identity
TELEGRAM_BOT_TOKEN = _env("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = _env("TELEGRAM_CHAT_ID")

# ------------------------------------------------------------------- wallets
# The 10 wallets being followed. Regenerate with rerank.py every REBALANCE_DAYS
# against a refreshed research database -- the strategy is defined on a rolling
# ranking, not on a fixed list, and a stale list decays.
WALLETS_FILE = ROOT / "wallets.json"


def wallets():
    return [w.lower() for w in json.loads(WALLETS_FILE.read_text())]


REBALANCE_DAYS = 61  # re-rank every ~2 months, matching the validated fold length

# DEFAULT OFF, deliberately. See REBALANCE_WARNING.md.
#
# rebalance.py ranks a much WIDER universe than the one the +9.01% walk-forward
# was validated on. Run on the identical 61-day window, it selected 10 wallets of
# which ZERO were in the research panel, with roughly 4x the net P&L of the
# panel's best. They are legitimate -- measured maker share 0.00, pure takers,
# not market makers -- but the research panel never saw them, because wallets
# too active for the data API's 10,000-fill ceiling were excluded from it and
# never backfilled.
#
# So the on-box ranking is probably finding BETTER traders, and is certainly
# finding DIFFERENT ones. Letting it fire unattended would silently swap a
# validated selection for an unvalidated one on day 61. Turn it on only after
# deciding which universe you want.
AUTO_REBALANCE = _env("AUTO_REBALANCE", 0, int)

# How far back a ranking looks, counting only outcomes already settled when it
# runs. Six months, not two: re-tested on six re-ranking schedules (STRATEGY.md),
# ten wallets ranked on 180 days averaged 9.7% per 61 days against 5.8% on 61
# days, held up with each fold's best wallet removed, and cut the worst fold from
# -17% to -0.7%. The list is still re-ranked every REBALANCE_DAYS.
REBALANCE_LOOKBACK_DAYS = _env("REBALANCE_LOOKBACK_DAYS", 180, int)
# Exclude wallets whose sampled maker share exceeds 35%. Off: the validated ranking
# never applied it, and applied to the research it roughly halved the return
# (15.68% to 7.88%, STRATEGY.md "The market-maker screen"). Maker share is still
# measured and printed for every pick.
REBALANCE_MAKER_SCREEN = _env("REBALANCE_MAKER_SCREEN", 0, int)
# Kick off at this local hour so a 30-45 minute job never overlaps the report.
REBALANCE_HOUR = _env("REBALANCE_HOUR", 4, int)
REBALANCE_MAX_MINUTES = _env("REBALANCE_MAX_MINUTES", 180, int)
STATE_FILE = ROOT / "data" / "state.json"

# ------------------------------------------------------------------ strategy
# Copy a fill only when its price sits inside this band. Validated: 0.30-0.90
# roughly doubled returns versus copying everything, by excluding both longshots
# and near-certainties. See STRATEGY.md.
ENTRY_MIN = 0.30
ENTRY_MAX = 0.90

# Paper size = the wallet's own size * PAPER_SCALE, capped. Mirroring their
# sizing proportionally is what the backtest measured, so keep the shape and
# scale the magnitude to a bankroll you would actually risk.
PAPER_SCALE = _env("PAPER_SCALE", 0.03, float)      # 3% of their size
PAPER_MAX_PER_TRADE = _env("PAPER_MAX_PER_TRADE", 500.0, float)
PAPER_BANKROLL = _env("PAPER_BANKROLL", 10_000.0, float)

# Sizing stays LINEAR in their stake. Tested at matched risk over 90 days,
# amplifying their conviction did WORSE than linear in the full period and in
# the first half (power-1.5 $14,169 and power-2 $13,279 against linear $16,880),
# because return per dollar barely varies with their bet size -- Spearman rho
# 0.034 -- while concentration risk rises sharply. Their $173,000 bet and their
# $500 bet earn statistically indistinguishable returns, so weighting the big
# one harder buys variance and no premium.
#
# Ignore-their-size (flat) actually scored highest, but it is not adopted: it was
# not what the walk-forward validated, and staking a flat amount on their $4 bet
# would put us at 7,500% of their size, which is uncopyable at any real scale.

# Skip entries where THEY staked less than this. Their smallest decile ($0-$4)
# returns 5.76% against ~13% for everything above it, and at 3% scale we would be
# staking around twelve cents on those. Removing them costs almost nothing
# ($16,817 vs $16,880 over 90 days) and drops ~1,370 dust positions that would
# otherwise clutter every notification.
# Entries only -- an exit is mirrored no matter how small.
MIN_THEIR_STAKE = _env("MIN_THEIR_STAKE", 50.0, float)

# Ceiling on TOTAL open paper capital in one outcome token, summed across every
# followed wallet.
#
# The per-trade cap is per fill, so it does nothing about correlated wallets
# stacking the same bet. Three of the followed wallets turn out to enter the
# same token within a median of ZERO minutes, half a cent apart, at stakes
# within 15% of each other -- one operator across three addresses, or three bots
# on one feed. They overlap on 52-56% of their positions. Without this cap a
# single outcome silently collects three mirrored positions, which is triple the
# exposure the sizing rules intend.
#
# Set to the per-trade cap so total exposure to any one outcome can never exceed
# what a single trade is allowed to be.
MAX_PER_TOKEN = _env("MAX_PER_TOKEN", PAPER_MAX_PER_TRADE, float)

# Bench a followed wallet after this many straight resolved losses: its new
# positions are skipped until one of its bets wins. 0 turns it off.
#
# Re-tested across six re-ranking schedules (STRATEGY.md): +2.5 points per 61
# days on its own and it helped in all six. It survived treating every outcome as
# known a day late, and a placebo that benched after wins instead hurt. Wallets
# run hot and cold at short horizons; the bench steps out of the cold runs.
#
# To see a benched wallet win again the bot has to follow trades it did NOT copy,
# so every copyable position a followed wallet opens is tracked to settlement in
# the `shadow` table (pmpaper/streak.py).
STREAK_SKIP_LOSSES = _env("STREAK_SKIP_LOSSES", 2, int)
# Settling those positions means asking Gamma whether their markets resolved,
# inside the poll loop. So each sweep makes at most this many lookups, an
# unresolved market is re-asked about at most hourly, and a market that closed
# without a clean result is given up on after SHADOW_VOID_DAYS.
SHADOW_CHECKS_PER_SWEEP = _env("SHADOW_CHECKS_PER_SWEEP", 8, int)
SHADOW_RECHECK_SECONDS = 3600
SHADOW_VOID_DAYS = 30

# Skip competitions the followed wallets have been losing money on.
#
# At each ranking, rerank.py or rebalance.py groups the selected wallets'
# copyable positions settled in the ranking window by competition and lists any
# where they lost money, with at least COMPETITION_MIN_SHARE of that capital and
# COMPETITION_MIN_POSITIONS positions behind it. New entries there are skipped
# until the next ranking. +0.9 points on its own across six schedules, about +3.7
# together with the bench.
SKIP_LOSING_COMPETITIONS = _env("SKIP_LOSING_COMPETITIONS", 1, int)
SKIP_COMPETITIONS_FILE = Path(_env("SKIP_COMPETITIONS_FILE", str(ROOT / "skip_competitions.json")))
COMPETITION_MIN_SHARE = 0.01
COMPETITION_MIN_POSITIONS = 15

# Copy only markets scheduled to settle within this many days. 0 turns it off.
#
# Every other figure in this project measures return per dollar, which treats 10%
# in three hours and 10% in three months as the same trade. They are not: the
# second holds the bankroll for a hundred days. Tested across six schedules on the
# recommended configuration (sweep_settle_window.py): a seven-day cap returned
# 15.68% per 61 days against 14.02% uncapped, with a better worst phase (13.07%
# against 12.38%) and a better return once each fold's best wallet is removed
# (7.75% against 5.56%) -- while holding the money for a fifteenth of the time,
# 29.6% per dollar-day against 2.0%.
#
# The scheduled end arrives on the market object, so this is decided at entry like
# the other two rules. It is a noisy field -- plenty of fast markets carry a
# far-future placeholder end, and positions in them settled in a median of 0.19
# days -- which is why the cap is a week rather than a day.
MAX_DAYS_TO_SETTLE = _env("MAX_DAYS_TO_SETTLE", 7, int)

# ------------------------------------------------------------------- capacity
# Size to the liquidity actually resting rather than to a fixed dollar cap.
#
# OFF while paper trading, deliberately. Turning it on changes which dollars the
# ledger commits, and the forward test needs to stay comparable with itself. The
# MEASUREMENT runs either way: every copied buy records what the whole book would
# have charged for that stake and how much of it the resting orders could absorb,
# so the cost of size is quantified long before it is ever paid.
#
# This is the one gap that paper trading cannot close on its own. The ledger fills
# in full at their price however thin the book, while 24 of the first 140 quoted
# buys were already larger than everything resting at the best price -- at $500
# stakes, with the cap now at $1,000. Turn this on before real money, not after.
SIZE_TO_DEPTH = _env("SIZE_TO_DEPTH", 0, int)

# ------------------------------------------------------------------ stop rules
# Thresholds chosen in advance, checked daily, reported in the digest. Each one
# sits outside the range six schedules of research produced, so crossing it means
# the live result has left the distribution the strategy was validated on. See
# pmpaper/tripwire.py for what each is measured against.
TRIPWIRE_FOLD_RETURN = _env("TRIPWIRE_FOLD_RETURN", -0.05, float)
TRIPWIRE_DRAWDOWN = _env("TRIPWIRE_DRAWDOWN", 0.15, float)
TRIPWIRE_SLIPPAGE = _env("TRIPWIRE_SLIPPAGE", 0.08, float)
TRIPWIRE_CONCENTRATION = _env("TRIPWIRE_CONCENTRATION", 0.60, float)

# Skip prop markets on leagues the US venue does not offer them for.
#
# Polymarket US lists every league, but on niche competitions it offers only the
# moneyline -- no over/under, spread, both-teams-to-score or exact score. Copying
# those is measuring a trade that could never have been placed.
#
# Measured over 90 days this removes 124 of 2,160 copied positions, 1.7% of
# capital, and costs 0.17pp of return (+17.28% -> +17.11%). Props on the major
# competitions below ARE tradeable and are kept; FIFA World Cup qualifier props
# alone are 55% of all prop capital, so their inclusion is what makes the filter
# nearly free rather than a ~1.9pp drag.
# 0 = copy every prop, 1 = skip props only where the venue cannot trade them,
# 2 = skip ALL props.
#
# Set to 2 on evidence, not on the venue constraint. Holding wallet selection
# fixed and splitting the test folds by market type, the SAME wallets returned
# +10.66% on 2,888 moneyline positions and -2.66% on 544 prop positions. The
# major-league props -- the ones the venue does allow -- were the worst of it at
# -4.86%, negative in 3 of 5 folds. Measured on history props looked like the
# best part of the book at +36.15%; ranked forward they lose. Prop markets are
# thin and their prices carry less information.
SKIP_PROPS = _env("SKIP_PROPS", 2, int)
SKIP_NICHE_PROPS = SKIP_PROPS  # back-compat for anything still reading the old name

PROP_MARKET = r"(o/u\s*\d|over/under|\bspread\s*:|\bhandicap|both teams to score|exact score|total\s+(goals|points|score|runs)|first\s+(goal|team\s+to\s+score))"

# Slug prefixes whose props the US venue does list.
MAJOR_LEAGUES = {
    "mlb", "nba", "nfl", "nhl", "mls", "cfb", "cbb", "nwsl", "usl1", "uslc",
    "ucl", "uel", "epl", "lal", "bun", "sea", "fl1", "fifwc",
    "atp", "wta", "golf", "ufc",
    "lol", "cs2", "dota2", "lec", "lck", "lpl",
}

# ------------------------------------------------------------------ endpoints
# Version 2 only, through pmpaper/dataapi.py: version 1 was retired 2026-11-02.
DATA_API = "https://data-api.polymarket.com"
GAMMA_API = "https://gamma-api.polymarket.com"
CLOB_API = "https://clob.polymarket.com"

# Slippage measurement. The ledger books every mirrored entry at the whale's own
# fill price, because that is what the walk-forward measured -- but it is not
# what a follower would pay. We are up to POLL_SECONDS behind them and have to
# cross the spread to follow, and neither cost is anywhere in the backtest.
#
# So at the moment of copying we record the best price actually resting on the
# book. This has to be captured live: a quote taken tomorrow says nothing about
# what was available today, which is why it is on by default. It costs one extra
# request per copied fill.
#
# Note the /price endpoint names sides by which side of the BOOK the order sits
# on, not by what you are doing: side=buy returns the best BID. Using it to
# price a purchase would understate slippage by the whole spread, so the book is
# read directly instead.
QUOTE_ON_COPY = _env("QUOTE_ON_COPY", 1, int)
QUOTE_TIMEOUT = 8                   # a measurement must never stall the ledger
# Only quote a fill we saw recently. On a first run the poller replays six hours
# of history; pricing those against a book read now would measure six hours of
# drift and report it as spread cost, which is worse than measuring nothing.
QUOTE_MAX_LAG = 600

# The data API returns TAKER fills only. For copy-trading that is the right
# half: a resting maker order is not something a follower can act on anyway.
# Measured on the live ledger: the bot's own loop was not the delay. In 67% of
# polls even the freshest fill was already more than two minutes old when the
# feed published it, while 10% arrived inside a minute -- the feed's lag is
# erratic, not a floor. Polling harder only catches the fills it has already
# published, so this is as fast as the rate limits comfortably allow and no
# faster. Reading fills from the chain is the only way past the feed itself.
POLL_SECONDS = _env("POLL_SECONDS", 20, int)
TRADES_PER_POLL = 100
# Each poll asks for every fill since the wallet's watermark, following the
# cursor back up to this many pages of 1,000. One page in normal running; after
# an outage it is what lets the shadow ledger catch up on the whole gap.
CATCHUP_PAGES = 30
# A fill first seen more than this long after it happened is recorded but never
# copied: booked at their price it would be hindsight, not a trade. In normal
# running no fill has arrived more than 11 minutes late (max 653s over 1,655
# fills), so this only fires after an outage or in a new wallet's first replay.
MAX_FILL_AGE = _env("MAX_FILL_AGE", 1800, int)
# Ten feeds are ten independent round trips, so they go out together. Every write
# still happens on one thread: two writers would interleave a fill and the
# position it belongs to.
POLL_WORKERS = _env("POLL_WORKERS", 6, int)

# Resolution and reconciliation used to run in bursts every tenth poll, which
# could block the fill path for over a minute at a time. They now run every cycle
# on a budget -- a few lookups, a couple of wallets -- so a sweep can never delay
# a copy.
RESOLVE_EVERY_N_POLLS = 1
RESOLVE_CHECKS_PER_SWEEP = 8
MARKET_RECHECK_SECONDS = 600
# The CLOB serves both book quotes and market lookups. Its own budget, so a run
# of resolution checks cannot slow down the quote taken at the moment of copying.
CLOB_RATE_PER_SEC = 4.0

# Reconciliation against the wallets' LIVE holdings (/positions). This is what
# catches an exit the trades feed cannot show us: the data API returns taker
# fills only, so a whale leaving via a resting sell order is invisible there --
# but their position simply disappears here. It also supplies curPrice, which is
# what lets open positions be marked to market instead of sitting at cost.
#
# Measured on the tracked wallets: 88% of their positions are held to
# resolution, 7% sold out entirely, 5% partially sold, and 9% of their
# wallet-market pairs involve buying BOTH outcomes -- an exit that would
# otherwise be misread as a brand new position.
# One wallet per cycle in rotation, rather than all ten every tenth cycle: the
# same coverage, without a burst of up to forty paged requests at half a request
# per second blocking the fill path for a minute and a half.
RECONCILE_EVERY_N_POLLS = 1
RECONCILE_WALLETS_PER_CYCLE = 1
RECONCILE_PAGE = 500
RECONCILE_MAX_PAGES = 4
# Ignore trivial share-count drift (rounding, dust) when deciding they exited.
EXIT_EPSILON = 0.02                 # 2% of the last observed size
# A mark is untrustworthy when the book is this wide; flag rather than pretend.
WIDE_SPREAD = 0.10
# Steady-state demand is tiny -- ten trade polls a minute, 0.17/s. What trips the
# data API's limiter is reconciliation: forty /positions pages fired back to back
# every ten minutes, which at the shared rate is twenty seconds of sustained
# requests. Lowering the global rate did not fix it because the burst still ran
# at whatever the limit was.
#
# So reconciliation gets its OWN budget, slow enough that its burst spreads
# harmlessly across the window it has available. Trade polls keep the faster one
# and stay responsive.
HTTP_RATE_LIMIT_PER_SEC = 2.0
RECONCILE_RATE_PER_SEC = 0.5   # 40 pages spread over ~80s, inside a 600s window
HTTP_TIMEOUT = 30
HTTP_RETRIES = 5

# -------------------------------------------------------------------- report
REPORT_HOUR = _env("REPORT_HOUR", 23, int)          # local hour, 24h clock
REPORT_TZ = _env("REPORT_TZ", "America/Los_Angeles")

# Positions resolving further out than this are broken out separately in the
# report. Most copied trades settle within a day, but the crypto and politics
# futures sit open for months and would otherwise look like a stalled bot.
LONG_DATED_DAYS = 7

# Alert if a poll cycle keeps failing, so silence never gets mistaken for
# "no trades happened".
# A copy failure is otherwise invisible: --status still reads healthy because
# fills keep arriving, and only the newest position's timestamp gives it away.
# One missing column stalled every new position for five hours that way. Alert
# on it, with a cooldown so a persistent fault reports once an hour, not once a
# minute.
ERROR_ALERT_COOLDOWN = 3600

FAILURE_ALERT_AFTER = 10

# ---------------------------------------------------------------- storage
DB_PATH = Path(_env("PAPER_DB", str(ROOT / "data" / "paper.db")))
LOG_DIR = ROOT / "logs"
LOG_LEVEL = _env("LOG_LEVEL", "INFO")

# Notifications can be muted per type without stopping the ledger.
NOTIFY_ON_OPEN = _env("NOTIFY_ON_OPEN", 1, int)
NOTIFY_ON_CLOSE = _env("NOTIFY_ON_CLOSE", 1, int)
NOTIFY_MIN_STAKE = _env("NOTIFY_MIN_STAKE", 0.0, float)  # suppress dust alerts
