import sqlite3

import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS markets (
    condition_id      TEXT PRIMARY KEY,
    question          TEXT,
    slug              TEXT,
    category          TEXT,
    raw_category      TEXT,
    end_date          TEXT,
    closed_time       TEXT,
    uma_end_date      TEXT,
    resolution_ts     INTEGER,
    outcomes          TEXT,
    outcome_prices    TEXT,
    resolved_index    INTEGER,
    resolution_clean  INTEGER,
    neg_risk          INTEGER,
    fee_rate          REAL,
    fee_exponent      REAL,
    fee_taker_only    INTEGER,
    fee_rebate_rate   REAL,
    fee_type          TEXT,
    fees_enabled      INTEGER,
    volume            REAL
);

CREATE TABLE IF NOT EXISTS tokens (
    token_id      TEXT PRIMARY KEY,
    condition_id  TEXT,
    outcome       TEXT,
    outcome_index INTEGER
);
CREATE INDEX IF NOT EXISTS idx_tokens_cond ON tokens(condition_id);

CREATE TABLE IF NOT EXISTS wallets (
    wallet          TEXT PRIMARY KEY,
    discovery_src   TEXT,
    first_seen_ts   INTEGER,
    last_seen_ts    INTEGER,
    n_fills_api     INTEGER DEFAULT 0,
    api_capped      INTEGER DEFAULT 0,
    onchain_backfilled INTEGER DEFAULT 0,
    maker_pct       REAL,
    maker_pct_n     INTEGER,
    maker_pct_lo    REAL,
    maker_pct_hi    REAL
);

-- One row per fill. source is 'api' or 'chain'. is_maker/fee are only ever
-- populated from chain rows; the data API does not expose them.
CREATE TABLE IF NOT EXISTS fills (
    wallet        TEXT NOT NULL,
    token_id      TEXT,
    condition_id  TEXT,
    side          TEXT,
    size          REAL,
    price         REAL,
    ts            INTEGER,
    tx_hash       TEXT,
    log_index     INTEGER,
    block         INTEGER,
    is_maker      INTEGER,
    fee           REAL,
    exchange_version TEXT,
    source        TEXT,
    PRIMARY KEY (wallet, tx_hash, log_index)
);
CREATE INDEX IF NOT EXISTS idx_fills_wallet_ts ON fills(wallet, ts);
CREATE INDEX IF NOT EXISTS idx_fills_cond ON fills(condition_id);
CREATE INDEX IF NOT EXISTS idx_fills_token ON fills(token_id);

-- A position is one wallet's net exposure to one outcome token, closed out by
-- resolution. entry_price is size-weighted over buys.
CREATE TABLE IF NOT EXISTS positions (
    wallet          TEXT,
    token_id        TEXT,
    condition_id    TEXT,
    period          TEXT,
    n_fills         INTEGER,
    shares_bought   REAL,
    shares_sold     REAL,
    net_shares      REAL,
    entry_price     REAL,
    exit_price      REAL,
    capital_at_risk REAL,
    gross_pnl       REAL,
    fees_paid       REAL,
    net_pnl         REAL,
    return_per_dollar REAL,
    first_ts        INTEGER,
    last_ts         INTEGER,
    resolution_ts   INTEGER,
    holding_period_s INTEGER,
    resolved        INTEGER,
    fee_basis       TEXT,
    PRIMARY KEY (wallet, token_id, period)
);
CREATE INDEX IF NOT EXISTS idx_pos_wallet ON positions(wallet, period);

CREATE TABLE IF NOT EXISTS wallet_metrics (
    wallet            TEXT,
    period            TEXT,
    n_trades          INTEGER,
    n_markets         INTEGER,
    n_positions       INTEGER,
    n_resolved        INTEGER,
    capital_at_risk   REAL,
    net_pnl           REAL,
    gross_pnl         REAL,
    fees_paid         REAL,
    mean_ret_per_dollar REAL,
    cap_weighted_ret  REAL,
    sd_ret            REAL,
    t_stat            REAL,
    t_stat_reliable   INTEGER,
    top1_profit_share REAL,
    top5pct_profit_share REAL,
    maker_pct         REAL,
    maker_pct_n       INTEGER,
    api_completeness  REAL,
    median_hold_s     INTEGER,
    max_drawdown      REAL,
    pnl_sports        REAL,
    pnl_politics      REAL,
    pnl_crypto        REAL,
    pnl_other         REAL,
    days_active       INTEGER,
    pnl_per_day       REAL,
    is_market_maker   INTEGER,
    mm_reasons        TEXT,
    PRIMARY KEY (wallet, period)
);

CREATE TABLE IF NOT EXISTS edge_decay (
    wallet     TEXT,
    token_id   TEXT,
    tx_hash    TEXT,
    log_index  INTEGER,
    fill_ts    INTEGER,
    fill_price REAL,
    side       TEXT,
    lag_s      INTEGER,
    px_at_lag  REAL,
    gap_s      INTEGER,
    observable INTEGER,
    PRIMARY KEY (wallet, tx_hash, log_index, lag_s)
);

-- Aggregates from uniform on-chain block sampling. This is the unbiased view of
-- who was active: it is drawn from the chain, not from the leaderboard, so it
-- carries no survivorship selection. Because discovery logs are decoded anyway,
-- they also give a free unbiased maker/taker sample per wallet.
CREATE TABLE IF NOT EXISTS discovery_samples (
    wallet       TEXT PRIMARY KEY,
    fills_seen   INTEGER DEFAULT 0,
    maker_seen   INTEGER DEFAULT 0,
    windows_seen INTEGER DEFAULT 0,
    first_block  INTEGER,
    last_block   INTEGER,
    era_v1_fills INTEGER DEFAULT 0,
    era_v2_fills INTEGER DEFAULT 0,
    notional     REAL DEFAULT 0
);

-- Resumability. Any long job records completed units here and skips them.
CREATE TABLE IF NOT EXISTS collection_state (
    job     TEXT,
    key     TEXT,
    status  TEXT,
    detail  TEXT,
    updated INTEGER,
    PRIMARY KEY (job, key)
);

CREATE TABLE IF NOT EXISTS run_log (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      INTEGER,
    job     TEXT,
    event   TEXT,
    detail  TEXT
);
"""


def connect():
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(config.DB_PATH, timeout=60)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    return con


# CREATE TABLE IF NOT EXISTS silently does nothing when the table already exists,
# so a column added to SCHEMA later never reaches a database created before it.
# These are applied on every init and are no-ops once present.
MIGRATIONS = [
    ("wallet_metrics", "api_completeness", "REAL"),
    ("wallet_metrics", "cap_weighted_ret", "REAL"),
    ("wallets", "maker_pct_lo", "REAL"),
    ("wallets", "maker_pct_hi", "REAL"),
]


def init():
    con = connect()
    con.executescript(SCHEMA)
    for table, col, typ in MIGRATIONS:
        cols = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        if col not in cols:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
    con.commit()
    return con


def mark_done(con, job, key, status="done", detail=""):
    import time
    con.execute(
        "INSERT OR REPLACE INTO collection_state(job,key,status,detail,updated) VALUES (?,?,?,?,?)",
        (job, str(key), status, detail, int(time.time())),
    )


def is_done(con, job, key):
    r = con.execute(
        "SELECT status FROM collection_state WHERE job=? AND key=?", (job, str(key))
    ).fetchone()
    return r is not None and r["status"] == "done"


def done_keys(con, job):
    return {
        r["key"]
        for r in con.execute(
            "SELECT key FROM collection_state WHERE job=? AND status='done'", (job,)
        )
    }


def log_event(con, job, event, detail=""):
    import time
    con.execute(
        "INSERT INTO run_log(ts,job,event,detail) VALUES (?,?,?,?)",
        (int(time.time()), job, event, detail),
    )
    con.commit()
