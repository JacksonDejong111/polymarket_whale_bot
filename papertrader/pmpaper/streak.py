"""The losing-streak bench, and the shadow ledger it reads.

A followed wallet is benched while its last STREAK_SKIP_LOSSES resolved copyable
positions were all losses: its new entries are skipped until one of its bets
wins. Re-tested across six re-ranking schedules in the research (STRATEGY.md,
sweep_streak_robust.py, sweep_candidates.py), it added about 2.5 points per 61
days, and it survived treating every outcome as known up to a day late, counting
a bad slate as one result, and a placebo that benched after wins instead -- which
hurt.

The rule reads the WALLET's record, not ours. A skipped trade still has an
outcome, and a bot that only watched the trades it copied would never see a
benched wallet win again: it would stay benched forever. So every copyable
position a followed wallet opens is tracked here to settlement, copied or not,
from their own fills.

Matching the research:
  - a position is one wallet's exposure to one outcome token;
  - it is tracked from its first copyable buy -- inside the entry band, their
    stake at least MIN_THEIR_STAKE, not a prop -- and every fill of theirs on
    that token counts toward it, including any the bot saw earlier;
  - its result is their P&L at resolution: sale proceeds plus shares still held
    at the payout, minus cost. Fees are left out; only the sign is used;
  - the bench is decided once, at that first buy, and covers the whole position,
    adds included;
  - results that became known at the same moment count the loss first and the
    win last, as the research's sort did, so a wallet that bet both sides of one
    market is never benched by the side that had to lose.

Two limits. The trades feed carries taker fills only, so a sale through a resting
order is invisible and that position is scored as if held -- the same blind spot
the research data had. And a result is dated when the bot learns it, never before
the market resolves, so the bench can start late but never early.
"""

import time

import config
from pmpaper import log

LOGGER = log.get("streak")
EPS = 1e-9


def benched(con, wallet):
    """The wallet's last STREAK_SKIP_LOSSES results if every one was a loss,
    otherwise None."""
    k = config.STREAK_SKIP_LOSSES
    if k <= 0:
        return None
    rows = con.execute(
        """SELECT title, pnl, settled_ts FROM shadow
           WHERE wallet=? AND status='settled'
           ORDER BY settled_ts DESC, resolved_ts DESC, pnl DESC LIMIT ?""", (wallet, k)).fetchall()
    if len(rows) == k and all(r["pnl"] < 0 for r in rows):
        return rows
    return None


def last_result(con, wallet):
    return con.execute(
        """SELECT title, pnl FROM shadow WHERE wallet=? AND status='settled'
           ORDER BY settled_ts DESC, resolved_ts DESC, pnl DESC LIMIT 1""", (wallet,)).fetchone()


def record(con, wallet, fill, copyable, holding):
    """Fold one of their fills into the shadow ledger. Returns the position's
    decision -- 'copy' or 'benched' -- or None when the position is not tracked.

    Does not commit. It rides the caller's transaction, so a fill that fails to
    record leaves no half-counted shadow position behind either.
    """
    token = str(fill.get("asset") or "")
    side = fill.get("side")
    size = float(fill.get("size") or 0)
    price = float(fill.get("price") or 0)
    row = con.execute("SELECT decision, status FROM shadow WHERE wallet=? AND token_id=?",
                      (wallet, token)).fetchone()
    if row is None:
        if not (copyable and side == "BUY"):
            return None
        # A position we already hold was entered before this rule saw it, and
        # the rule is decided at entry: an add to it is never benched.
        decision = "copy" if holding or not benched(con, wallet) else "benched"
        prior = con.execute(
            """SELECT COALESCE(SUM(CASE WHEN side='BUY' THEN their_size END), 0) b,
                      COALESCE(SUM(CASE WHEN side='BUY' THEN their_size * price END), 0) c,
                      COALESCE(SUM(CASE WHEN side='SELL' THEN their_size END), 0) s,
                      COALESCE(SUM(CASE WHEN side='SELL' THEN their_size * price END), 0) p
               FROM fills WHERE wallet=? AND token_id=?""", (wallet, token)).fetchone()
        con.execute(
            """INSERT INTO shadow(wallet,token_id,condition_id,title,slug,opened_ts,
                                  bought,cost,sold,proceeds,decision)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (wallet, token, fill.get("conditionId"), fill.get("title"), fill.get("slug"),
             int(fill.get("timestamp") or time.time()),
             prior["b"], prior["c"], prior["s"], prior["p"], decision))
        if decision == "benched":
            LOGGER.info("%s benched: not copying new position %s", wallet[:10], token[:12])
    else:
        decision = row["decision"]
        if row["status"] != "open":
            return decision
    if side == "BUY":
        con.execute("UPDATE shadow SET bought=bought+?, cost=cost+? WHERE wallet=? AND token_id=?",
                    (size, size * price, wallet, token))
    elif side == "SELL":
        con.execute("UPDATE shadow SET sold=sold+?, proceeds=proceeds+? WHERE wallet=? AND token_id=?",
                    (size, size * price, wallet, token))
    return decision


def close(con, row, won, resolved_ts, now):
    """Score one tracked position against its market's resolution."""
    net = row["bought"] - row["sold"]
    if net < -EPS:
        # More sold than bought: the shares came from somewhere the feed cannot
        # see. The research excluded these rather than invent a result.
        status, pnl = "void", None
    else:
        status = "settled"
        pnl = row["proceeds"] + max(net, 0.0) * (1.0 if won else 0.0) - row["cost"]
    con.execute(
        """UPDATE shadow SET status=?, pnl=?, resolved_ts=?, settled_ts=?
           WHERE wallet=? AND token_id=?""",
        (status, pnl, resolved_ts, now, row["wallet"], row["token_id"]))
    return status


def void(con, row, now):
    """A position that can never be scored: the market closed without a clean
    result, or its token cannot be matched."""
    con.execute("UPDATE shadow SET status='void', settled_ts=? WHERE wallet=? AND token_id=?",
                (now, row["wallet"], row["token_id"]))
