import re
import sqlite3

import config

SCHEMA = """
-- One row per mirrored fill. seen_key is the natural dedupe key: the data API
-- has no per-fill id, and the same fill reappears on every poll until the
-- watermark moves past it.
CREATE TABLE IF NOT EXISTS fills (
    seen_key     TEXT PRIMARY KEY,
    wallet       TEXT NOT NULL,
    tx_hash      TEXT,
    condition_id TEXT,
    token_id     TEXT,
    outcome      TEXT,
    title        TEXT,
    side         TEXT,
    price        REAL,
    their_size   REAL,
    their_usd    REAL,
    paper_shares REAL,
    paper_usd    REAL,
    ts           INTEGER,
    copied       INTEGER,      -- 0 when filtered out, kept for the audit trail
    skip_reason  TEXT,
    created      INTEGER,
    -- What we could actually have transacted at, read from the book at the
    -- moment of copying. Slippage measurement only works forward.
    quote_price  REAL,
    quote_depth  REAL,         -- shares resting at that price
    quote_mid    REAL,
    quote_spread REAL,
    quote_ts     INTEGER,
    quote_lag    INTEGER,      -- seconds between their fill and our quote
    -- What the WHOLE book would have charged for this stake, not just the top of
    -- it. Paper trading fills in full at their price whatever the depth, so the
    -- cost of size is invisible unless it is measured here.
    quote_vwap     REAL,       -- volume-weighted price across the levels used
    quote_fillable REAL,       -- dollars the resting orders could absorb
    quote_levels   INTEGER
);
CREATE INDEX IF NOT EXISTS idx_fills_wallet_ts ON fills(wallet, ts);
CREATE INDEX IF NOT EXISTS idx_fills_cond ON fills(condition_id);

-- A paper position: one wallet's exposure to one outcome token.
CREATE TABLE IF NOT EXISTS positions (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    wallet         TEXT NOT NULL,
    condition_id   TEXT,
    token_id       TEXT,
    outcome        TEXT,
    title          TEXT,
    shares         REAL DEFAULT 0,     -- open paper shares
    cost           REAL DEFAULT 0,     -- paper cost of the shares STILL open
    cost_basis     REAL DEFAULT 0,     -- total ever staked; never reduced by a sell
    entry_price    REAL,               -- size-weighted average
    realized_pnl   REAL DEFAULT 0,     -- from partial sells
    opened_ts      INTEGER,
    last_ts        INTEGER,
    closed_ts      INTEGER,
    status         TEXT DEFAULT 'open',-- open | closed_sold | closed_resolved
    resolution     TEXT,               -- WIN | LOSS | SPLIT
    final_pnl      REAL,
    notified_open  INTEGER DEFAULT 0,
    notified_close INTEGER DEFAULT 0,
    their_shares   REAL,                -- their live size, last observed
    their_seen_ts  INTEGER,
    mark_price     REAL,                -- last mark-to-market price
    mark_ts        INTEGER,
    mark_source    TEXT,                -- live | stale | cost
    end_date       TEXT,
    -- The slippage-adjusted ledger, parallel to the booked one. The same
    -- dollars are committed either way, so cost and cost_basis are shared; only
    -- the share count and the P&L differ.
    real_shares       REAL,
    real_realized_pnl REAL DEFAULT 0,
    real_final_pnl    REAL,
    exit_quote_price  REAL,
    quoted_fills      INTEGER DEFAULT 0,
    total_fills       INTEGER DEFAULT 0,
    UNIQUE (wallet, token_id, opened_ts)
);
CREATE INDEX IF NOT EXISTS idx_pos_status ON positions(status);
CREATE INDEX IF NOT EXISTS idx_pos_wallet ON positions(wallet);
CREATE INDEX IF NOT EXISTS idx_pos_cond ON positions(condition_id);

-- Cache of market resolution so we do not re-ask Gamma about the same market.
CREATE TABLE IF NOT EXISTS markets (
    condition_id  TEXT PRIMARY KEY,
    title         TEXT,
    slug          TEXT,
    closed        INTEGER DEFAULT 0,
    resolved_index INTEGER,
    outcomes      TEXT,
    clob_token_ids TEXT,
    resolution_ts INTEGER,
    checked_ts    INTEGER,
    end_date      TEXT,               -- scheduled end, for "when does this settle"
    game_start    TEXT
);

-- Every copyable position a followed wallet opens, copied or not, followed to
-- settlement from THEIR fills. The losing-streak bench reads the wallet's own
-- record, and a trade we skipped still counts toward it.
CREATE TABLE IF NOT EXISTS shadow (
    wallet        TEXT NOT NULL,
    token_id      TEXT NOT NULL,
    condition_id  TEXT,
    title         TEXT,
    slug          TEXT,
    opened_ts     INTEGER,
    bought        REAL DEFAULT 0,      -- their shares and dollars, from the trades feed
    cost          REAL DEFAULT 0,
    sold          REAL DEFAULT 0,
    proceeds      REAL DEFAULT 0,
    decision      TEXT,                -- copy or benched, fixed at the first copyable buy
    status        TEXT DEFAULT 'open', -- open, settled or void
    pnl           REAL,                -- theirs, at resolution
    resolved_ts   INTEGER,
    settled_ts    INTEGER,             -- when the bot learned the result
    PRIMARY KEY (wallet, token_id)
);
CREATE INDEX IF NOT EXISTS idx_shadow_status ON shadow(status);
CREATE INDEX IF NOT EXISTS idx_shadow_wallet ON shadow(wallet, status, settled_ts);

-- Per-wallet poll watermark so restarts do not replay history or miss fills.
CREATE TABLE IF NOT EXISTS watermarks (
    wallet     TEXT PRIMARY KEY,
    last_ts    INTEGER,
    updated    INTEGER
);

-- Display names scraped off the trades feed, so notifications can say who
-- traded instead of showing hex. Cached, not authoritative: a wallet can change
-- its name, and the last one seen is good enough for a label.
CREATE TABLE IF NOT EXISTS wallet_names (
    wallet  TEXT PRIMARY KEY,
    name    TEXT,
    updated INTEGER
);

CREATE TABLE IF NOT EXISTS events (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      INTEGER,
    kind    TEXT,
    detail  TEXT
);

CREATE TABLE IF NOT EXISTS reports (
    day     TEXT PRIMARY KEY,   -- YYYY-MM-DD in the report timezone
    sent_ts INTEGER,
    body    TEXT
);
"""


_CONSTRAINTS = ("unique", "primary", "foreign", "check", "constraint")


def declared_columns(sql=SCHEMA):
    """Every column SCHEMA declares, as {table: [(column, definition), ...]}.

    Deriving this from SCHEMA rather than keeping a hand-written migration list
    is the whole point. CREATE TABLE IF NOT EXISTS silently does nothing to a
    table that already exists, so any column added to SCHEMA after a database
    was first created is simply absent from it, forever, with no error until
    something selects it. That is exactly how `positions.mark_price` went
    missing in production and took reconciliation down with it. A hand-kept list
    fixes one instance; reading SCHEMA fixes the class.
    """
    out = {}
    for m in re.finditer(r"CREATE TABLE IF NOT EXISTS (\w+)\s*\((.*?)\n\);",
                         sql, re.DOTALL):
        table, body = m.group(1), m.group(2)
        # Strip comments BEFORE splitting: a trailing "-- their live size, last
        # observed" contains a comma, and splitting first invents a column
        # called "last".
        body = "\n".join(re.sub(r"--.*", "", ln) for ln in body.splitlines())
        cols, depth, cur = [], 0, []
        for ch in body:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
            if ch == "," and depth == 0:
                cols.append("".join(cur))
                cur = []
            else:
                cur.append(ch)
        cols.append("".join(cur))

        defs = []
        for c in cols:
            c = re.sub(r"--.*", "", c).strip()
            if not c:
                continue
            parts = c.split()
            name, decl = parts[0], " ".join(parts[1:])
            if name.lower() in _CONSTRAINTS:
                continue
            # A PRIMARY KEY column cannot be added by ALTER, and NOT NULL needs a
            # default. Both are original-table columns in practice, so skipping
            # them loses nothing and keeps every generated ALTER legal.
            low = decl.lower()
            if "primary key" in low:
                continue
            if "not null" in low and "default" not in low:
                continue
            defs.append((name, decl))
        out[table] = defs
    return out


# Anything SCHEMA cannot express. Normally empty: add a column to SCHEMA and the
# migration is derived from it automatically.
MIGRATIONS = []


def migrate(con):
    """Bring an existing database up to the current SCHEMA. Idempotent."""
    applied = []
    have = {r[0] for r in con.execute(
        "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    wanted = declared_columns()
    for table, defs in wanted.items():
        if table not in have:
            continue
        cols = {r[1] for r in con.execute(f"PRAGMA table_info({table})").fetchall()}
        for col, decl in defs:
            if col not in cols:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
                applied.append(f"{table}.{col}")
    for table, col, decl in MIGRATIONS:
        cols = {r[1] for r in con.execute(f"PRAGMA table_info({table})").fetchall()}
        if col not in cols:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
            applied.append(f"{table}.{col}")
    if applied:
        con.commit()
    return applied


def connect():
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(config.DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    return con


def init():
    con = connect()
    con.executescript(SCHEMA)
    con.commit()
    added = migrate(con)
    if added:
        from pmpaper import log
        log.get("db").info("schema migrated: %s", ", ".join(added))
    return con


def log_event(con, kind, detail=""):
    import time
    con.execute("INSERT INTO events(ts,kind,detail) VALUES (?,?,?)",
                (int(time.time()), kind, str(detail)[:500]))
    con.commit()
