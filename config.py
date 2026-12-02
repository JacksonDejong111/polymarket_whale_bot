"""Single config file for the Polymarket skill-persistence research engine.

Every constant here was verified live against the APIs on 2026-09-08.
See DATA_ACCESS.md for the verification record. Values marked VERIFIED were
observed empirically, not read from documentation.
"""

import os
from pathlib import Path

ROOT = Path(__file__).parent
DB_PATH = ROOT / "data" / "polymarket.db"
LOG_DIR = ROOT / "logs"
REPORT_DIR = ROOT / "reports"
CHART_DIR = ROOT / "charts"

# ---------------------------------------------------------------- study window
# 12 months ending 2026-09-08. Block boundaries found by binary search on
# block timestamps against a Polygon archive node. VERIFIED.
WINDOW_START_ISO = "2025-09-08T00:00:00Z"
WINDOW_END_ISO = "2026-09-08T00:00:00Z"
WINDOW_START_TS = 1757289600
WINDOW_END_TS = 1788912000

BLOCK_WINDOW_START = 76_184_302  # 2025-09-08 00:00:00 UTC
BLOCK_V2_CUTOVER = 86_107_178  # 2026-04-28 00:00:00 UTC, CLOB V2 goes live
BLOCK_WINDOW_END = 93_413_711  # 2026-09-08 00:00:00 UTC

# The A/B boundary is the V2 cutover, not the midpoint of the year. Splitting at
# the midpoint would have put the platform migration inside period B, so a null
# gate result could not be told apart from the migration breaking the mapping.
# Splitting here makes the regime change the deliberate boundary and turns the
# gate into "does pre-migration skill survive into the era I would trade in".
# Periods are UNEQUAL: A = 232 days, B = 133 days. Every metric compared across
# them must be rate-normalised, never a raw total.
BLOCK_AB_SPLIT = BLOCK_V2_CUTOVER
AB_SPLIT_TS = 1777680000  # 2026-04-28 00:00:00 UTC
PERIOD_A_DAYS = 232
PERIOD_B_DAYS = 133
PERIOD_A_LABEL = "A (V1 era, 2025-09-08 to 2026-04-28)"
PERIOD_B_LABEL = "B (V2 era, 2026-04-28 to 2026-09-08)"

# Polygon produces ~48,163 blocks/day over this window. VERIFIED by regression
# on the four boundary points above.
BLOCKS_PER_DAY = 48_163

# ------------------------------------------------------------------- endpoints
GAMMA_API = "https://gamma-api.polymarket.com"
DATA_API = "https://data-api.polymarket.com"
CLOB_API = "https://clob.polymarket.com"

# Polygon RPCs. drpc enforces a 10k block range and ERRORS when exceeded.
# tenderly has no stated range limit but SILENTLY TRUNCATES large ranges --
# a 1M-block request returned 49 logs where the true count was 72,207.
# Never widen RPC_MAX_BLOCK_SPAN without re-running tools/verify_data_access.py.
RPC_ENDPOINTS = [
    "https://polygon.gateway.tenderly.co",  # full archive, ~5.2 req/s VERIFIED
    "https://polygon.drpc.org",             # full archive, hard 10k range cap
]
RPC_MAX_BLOCK_SPAN = 9_000        # under drpc's stated 10k ceiling; it rejects some
                                  # ranges below 10k too, so failover covers the rest
RPC_TRUNCATION_GUARD = True       # assert returned block range covers request
RPC_RATE_LIMIT_PER_SEC = 9.0      # per endpoint; 2 endpoints with failover,
                                  # 8 worker threads share each limiter
RPC_MAX_RETRIES = 5
RPC_BACKOFF_BASE = 1.6

# Public RPCs WITHOUT usable archive depth for this window -- do not re-add.
# polygon-rpc.com (403), rpc.ankr.com (auth), 1rpc.io (50-block cap),
# polygon-bor-rpc.publicnode.com (logs pruned before ~block 93.4M).

# --------------------------------------------------------------- contracts/ABI
# Polymarket migrated to CLOB V2 on 2026-04-28. The V1 and V2 OrderFilled
# events have DIFFERENT signatures and field layouts. Both are needed to cover
# the 12-month window. VERIFIED: V1 logs present at block 83.0M and absent at
# 87.0M; V2 logs absent at 83.0M and present at 87.0M.
EXCHANGE_V1 = "0x4bfb41d5b3570defd03c39a9a4d8de6bd8b8982e"
EXCHANGE_V1_NEGRISK = "0xc5d563a36ae78145c45a50134d48a1215220f80a"
EXCHANGE_V2 = "0xe111180000d2663c0091e4f400237545b87b996b"

V1_EXCHANGES = [EXCHANGE_V1, EXCHANGE_V1_NEGRISK]
V2_EXCHANGES = [EXCHANGE_V2]

# keccak of the event signatures. VERIFIED against observed topic0 values.
# V1: OrderFilled(bytes32,address,address,uint256,uint256,uint256,uint256,uint256)
TOPIC_ORDER_FILLED_V1 = "0xd0a08e8c493f9c94f29311604c9de1b4e8c8d4c06bd0c789af57f2d65bfec0f6"
# V2: OrderFilled(bytes32,address,address,uint8,uint256,uint256,uint256,uint256,bytes32,bytes32)
TOPIC_ORDER_FILLED_V2 = "0xd543adfd945773f1a62f74f0ee55a5e3b9b1a28262980ba90b1a89f2ea84d8ee"
TOPIC_ORDERS_MATCHED_V2 = "0x174b3811690657c217184f89418266767c87e4805d09680c39fc9c031c0cab7c"
TOPIC_FEE_CHARGED_V2 = "0x55bb3cade9d43b798a4fe5ffdd05024b2d7870df53920673bfc7e68047cd0ab1"

# maker and taker are BOTH indexed on OrderFilled (topics[2], topics[3]), so a
# wallet's fills can be pulled by topic filter without scanning every log.
TOPIC_INDEX_MAKER = 2
TOPIC_INDEX_TAKER = 3

# Maker/taker discriminator. VERIFIED on a 21-fill match: exactly one row had
# taker == the exchange contract itself, and that row's maker was the taker
# wallet named by OrdersMatched.takerOrderMaker. All other rows are maker fills.
# This is a direct read, not a proxy.
TAKER_SENTINEL_IS_EXCHANGE_ADDRESS = True

USDC_DECIMALS = 6
SHARE_DECIMALS = 6

# ----------------------------------------------------------------- collection
# data-api /trades caps at limit=1000 and offset=10000. VERIFIED: offset=20000
# returns {"error": "max historical trades offset of 10000 exceeded"}. There is
# NO working time filter -- from/startTs/before/after are all silently ignored,
# confirmed by four different params returning byte-identical responses.
# Consequence: at most 10,000 most-recent fills per wallet from this endpoint.
DATA_API_PAGE_LIMIT = 1000
DATA_API_MAX_OFFSET = 10_000
DATA_API_RATE_LIMIT_PER_SEC = 10.0  # 8 fetch threads share this limiter

GAMMA_PAGE_LIMIT = 100  # /markets/keyset max since 2026-05-14
GAMMA_RATE_LIMIT_PER_SEC = 4.0

# ------------------------------------------------------------ panel selection
# Wallet discovery is by uniform on-chain block sampling across the window, NOT
# from the leaderboard. Sampling all fills would mean ~1.05 billion OrderFilled
# events for the year, so the panel is drawn from sampled windows instead.
DISCOVERY_WINDOWS = 400           # evenly spaced sample windows across the year
DISCOVERY_WINDOW_BLOCKS = 60      # blocks per window (~2 min of chain time)
# Calibration matters here. The block sample covers 0.1393% of blocks, so a
# wallet seen with F fills implies roughly F/0.001393 fills/year. At F=30 that is
# ~21,500 fills/year -- far above the data API's 10,000-fill ceiling, meaning a
# threshold of 30 would have selected a panel of wallets whose history CANNOT be
# retrieved in full. F=3 implies ~2,150 fills/year, which fits comfortably.
# Wallets above CAPPED_FILLS_SEEN are expected to be truncated and are the
# backfill queue rather than the ordinary panel.
MIN_FILLS_FOR_PANEL = 3           # ~2,150 implied fills/year
CAPPED_FILLS_SEEN = 14            # ~10,050 implied fills/year, at the API ceiling

# Two discovery sources, deliberately complementary. Block sampling is
# activity-weighted and finds high-frequency wallets; market sampling weights by
# market and finds the patient low-turnover trader that block sampling would
# almost never draw. Using only the former would rebuild a frequency bias in
# place of the leaderboard bias.
MIN_MARKETS_FOR_PANEL = 3         # distinct sampled markets traded

# THE DATA API RETURNS TAKER FILLS ONLY. Verified on a maker-heavy wallet over an
# identical time span: 80/80 of its chain taker transactions appeared in the API,
# but only 80 of 1,090 maker transactions did -- and those were transactions that
# also contained one of its taker fills. 30/30 sampled API rows classified as
# taker via their receipts.
#
# Consequences, all load-bearing:
#   - maker % can NEVER be computed from API fills; it would be 0 by construction.
#     It comes from on-chain block sampling or sampled receipts, never the API.
#   - a wallet's API history is complete only to the extent it takes liquidity. A
#     wallet that makes 94% of the time has 6% of its activity visible, so its
#     entry prices, sizes and P&L reconstructed from the API are meaningless.
#   - this also explains most positions showing more shares sold than bought:
#     the maker-side acquisition is simply invisible.
#
# So the panel is restricted to taker-dominant wallets. That is not only a data
# necessity, it is the right scope: a market maker's edge is not copyable in the
# first place -- by the time a resting order is hit, the maker is quoting the
# other side. Maker share comes from the unbiased on-chain discovery sample.
MAX_MAKER_SHARE_FOR_PANEL = 0.35  # API captures >=65% of these wallets' fills
API_COMPLETENESS_FLOOR = 0.65     # reported per wallet as 1 - maker_share
PANEL_MAX_WALLETS = 6000          # cap on collection cost; selection is by
                                  # activity rank, and the cut is reported
MIN_DISTINCT_MARKETS = 10
MIN_RESOLVED_POSITIONS = 20       # positions with a known outcome

# maker % at panel scale comes from sampling each wallet's transactions and
# reading receipts, not from a full log pull. Report the binomial CI alongside.
MAKER_PCT_SAMPLE_TXS = 40
MAKER_PCT_MIN_SAMPLE = 15         # below this, report as unavailable not as 0

# Wallets whose data-api history hits DATA_API_MAX_OFFSET are truncated and lose
# their period A history. Backfill the most active ones on chain; record which
# wallets were backfilled and which were left capped so the coverage gap shows
# up in the report instead of silently biasing the panel toward slow traders.
BACKFILL_TOP_N_CAPPED = 50

# ------------------------------------------------------------------ metrics
CATEGORIES = ["sports", "politics", "crypto", "other"]
TOP_PCT_BUCKET = 0.05             # "top 5 percent of positions" concentration
MIN_TRADES_FOR_TSTAT = 30         # below this, t-stat is reported as unreliable

# Fee schedule is per-market and lives in the Gamma market object under
# feeSchedule {rate, exponent, takerOnly, rebateRate}. VERIFIED present.
# Do not hardcode a global rate; V1 and V2 differ and fees vary by feeType.
FEE_SOURCE = "gamma_market_feeSchedule"
FEE_FALLBACK_RATE = None          # None => mark the trade's fee as unknown

# ---------------------------------------------------------------- edge decay
# prices-history has ~60s resolution (median gap 60s at fidelity=1), so the +5s
# and +30s lags CANNOT be read from it. Sub-minute decay must come from the
# fill stream itself (median inter-trade gap ~14s on an active market, far
# worse on illiquid ones). Lags below the market's own inter-trade spacing are
# reported as not measurable rather than interpolated.
DECAY_LAGS_SEC = [5, 30, 120, 600]
DECAY_MIN_OBSERVABLE_LAG_SEC = 30  # below this, expect gaps on most markets
DECAY_PRICE_SOURCE = "fill_stream"  # not prices-history

# ------------------------------------------------------- market maker filter
MM_MAKER_PCT_THRESHOLD = 0.80
MM_MIN_TRADE_COUNT = 2000
MM_MAX_MEAN_RETURN_PER_TRADE = 0.005
MM_TWO_SIDED_SAME_MARKET_PCT = 0.30

# ---------------------------------------------------------------------- gate
GATE_TOP_DECILE = 0.10
GATE_MIN_WALLETS = 200            # below this the rank correlation is noise
GATE_BOOTSTRAP_ITERS = 2000

LOG_LEVEL = os.environ.get("PM_LOG_LEVEL", "INFO")
