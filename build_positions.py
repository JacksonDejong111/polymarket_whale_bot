"""Reconstruct per-wallet, per-position economics from fills plus resolution.

A position is one wallet's exposure to one outcome token. It is assigned to the
period containing its FIRST fill, because the entry is the decision being
scored -- assigning by resolution date would leak period B information into
period A rankings.

Two accounting hazards are handled explicitly rather than papered over:

1. Shares can be acquired without an order-book fill -- by minting a full set
   against collateral, or through neg-risk conversions. Such a wallet can show
   more shares sold than bought. Those positions are marked incomplete and are
   excluded from return statistics instead of producing a fabricated return.

2. Fees are only known exactly for chain-sourced fills. For data-API fills they
   are estimated from the market's own feeSchedule and the wallet's measured
   maker share, and the position records fee_basis so estimated and actual are
   never silently mixed in the output.
"""

import sys

import config
from pmlib import db, log

LOGGER = log.get("positions")
JOB = "positions"

EPS = 1e-9


def period_of(ts):
    return "A" if ts < config.AB_SPLIT_TS else "B"


def fee_for(price, size, mkt, is_maker, maker_pct):
    """Fee under the market's CURRENT schedule: rate * (p*(1-p))**exponent * size.

    The p*(1-p) form was derived from live chain fees, not from documentation. An
    earlier guess of rate*min(p,1-p)*size was wrong and overstated fees by up to
    2x near p=0.5. Verified against actual OrderFilled fees to ~1e-6:

        crypto_fees_v2 r=0.07  p=0.82 s=5.000   actual 0.051660  model 0.051660
        sports_fees_v3 r=0.05  p=0.60 s=12.500  actual 0.150000  model 0.150000
        sports_fees_v3 r=0.05  p=0.12 s=10.220  actual 0.053960  model 0.053962
        crypto_fees_v2 r=0.07  p=0.82 s=20.537  actual 0.212180  model 0.212188

    Two caveats, both material:

    1. Every schedule verified had exponent=1. Roughly half the fee-bearing
       markets carry exponent=2 (crypto_15_min, rate 0.25) and no live one was
       available to test, so the PLACEMENT of the exponent is unverified there
       and those fees are labelled accordingly.

    2. This is deliberately a counterfactual, not a reconstruction. The brief
       asks for profit after the CURRENT fee schedule applied per trade, and
       that is what this computes. Fees actually charged in the V1 era followed a
       different formula entirely -- observed V1 fills pay about 0.1*(1-p)*size,
       which the current schedule does not describe. Where a real fee exists on
       chain it is used instead of this function.
    """
    rate = mkt["fee_rate"]
    if rate is None or not mkt["fees_enabled"]:
        return 0.0, "none"
    exponent = mkt["fee_exponent"] if mkt["fee_exponent"] is not None else 1.0
    base = rate * ((price * (1.0 - price)) ** exponent) * size
    tag = "schedule" if exponent == 1 else "schedule_exp_unverified"
    if is_maker is not None:
        if mkt["fee_taker_only"] and is_maker:
            return 0.0, tag
        return base, tag
    # maker/taker unknown for this fill: charge the expected fee given how often
    # this wallet takes liquidity. Unbiased in expectation, noisy per position.
    if mkt["fee_taker_only"]:
        taker_share = 1.0 - (maker_pct if maker_pct is not None else 0.5)
        return base * taker_share, "estimated"
    return base, "estimated"


def main():
    con = db.init()
    db.log_event(con, JOB, "start")
    con.execute("DELETE FROM positions")
    con.commit()

    # Only the columns actually used. SELECT * over 350k+ markets pulls question
    # and description text into memory for no reason.
    markets = {
        r["condition_id"]: r
        for r in con.execute(
            """SELECT condition_id, resolution_clean, resolved_index, resolution_ts,
                      fee_rate, fee_exponent, fee_taker_only, fees_enabled
               FROM markets""")
    }
    token_meta = {
        r["token_id"]: (r["condition_id"], r["outcome_index"])
        for r in con.execute("SELECT token_id, condition_id, outcome_index FROM tokens")
    }
    maker_pcts = {
        r["wallet"]: (r["maker_seen"] / r["fills_seen"]) if r["fills_seen"] else None
        for r in con.execute("SELECT wallet,fills_seen,maker_seen FROM discovery_samples")
    }
    LOGGER.info("markets=%d tokens=%d", len(markets), len(token_meta))

    stats = {"positions": 0, "incomplete": 0, "unresolved": 0, "no_market": 0, "written": 0}
    # Separate connection for the streaming read. Holding an open read cursor on
    # one connection while writing through it keeps a read transaction open, and
    # the write then cannot upgrade while any other process is writing -- which
    # surfaces as "database is locked" no matter how long the busy timeout is.
    rcon = db.connect()
    cur = rcon.execute(
        """SELECT wallet, token_id, condition_id, side, size, price, ts, is_maker, fee, source
           FROM fills ORDER BY wallet, token_id, ts"""
    )

    key = None
    buf = []

    def flush(k, rows):
        if not k:
            return
        wallet, token_id = k
        cond, out_idx = token_meta.get(token_id, (None, None))
        if cond is None:
            cond = rows[0]["condition_id"]
        mkt = markets.get(cond)
        if mkt is None:
            stats["no_market"] += 1
            return
        stats["positions"] += 1

        bought = sum(r["size"] for r in rows if r["side"] == "BUY")
        sold = sum(r["size"] for r in rows if r["side"] == "SELL")
        cost = sum(r["size"] * r["price"] for r in rows if r["side"] == "BUY")
        proceeds = sum(r["size"] * r["price"] for r in rows if r["side"] == "SELL")
        net = bought - sold

        mp = maker_pcts.get(wallet)
        fees = 0.0
        bases = set()
        for r in rows:
            if r["source"] == "chain" and r["fee"] is not None:
                fees += r["fee"]
                bases.add("actual")
            else:
                f, b = fee_for(r["price"], r["size"], mkt, r["is_maker"], mp)
                fees += f
                bases.add(b)
        # Most-caveated basis wins, so a position is never labelled cleaner than
        # its weakest input.
        if "schedule_exp_unverified" in bases:
            fee_basis = "exponent_unverified"
        elif "estimated" in bases:
            fee_basis = "estimated"
        elif bases == {"actual"}:
            fee_basis = "actual"
        elif "actual" in bases:
            fee_basis = "mixed"
        else:
            fee_basis = "schedule"

        incomplete = net < -EPS
        if incomplete:
            stats["incomplete"] += 1

        resolved = mkt["resolution_clean"] == 1 and out_idx is not None
        if not resolved:
            stats["unresolved"] += 1
        payout = None
        if resolved:
            payout = 1.0 if out_idx == mkt["resolved_index"] else 0.0

        first_ts = min(r["ts"] for r in rows)
        last_ts = max(r["ts"] for r in rows)
        res_ts = mkt["resolution_ts"]

        if resolved and not incomplete:
            gross = proceeds + net * payout - cost
        else:
            gross = None
        netpnl = (gross - fees) if gross is not None else None
        cap = cost if cost > EPS else None
        rpd = (netpnl / cap) if (netpnl is not None and cap) else None

        # Holding period: entry until the exposure ends -- resolution if shares
        # were still held, otherwise the last fill that closed them out.
        if net > EPS and res_ts:
            hold = res_ts - first_ts
        else:
            hold = last_ts - first_ts

        con.execute(
            """INSERT OR REPLACE INTO positions
               (wallet,token_id,condition_id,period,n_fills,shares_bought,shares_sold,
                net_shares,entry_price,exit_price,capital_at_risk,gross_pnl,fees_paid,
                net_pnl,return_per_dollar,first_ts,last_ts,resolution_ts,holding_period_s,
                resolved,fee_basis)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                wallet, token_id, cond, period_of(first_ts), len(rows), bought, sold, net,
                (cost / bought) if bought > EPS else None, payout, cap, gross, fees,
                netpnl, rpd, first_ts, last_ts, res_ts, hold,
                1 if (resolved and not incomplete) else 0, fee_basis,
            ),
        )
        stats["written"] += 1

    for row in cur:
        k = (row["wallet"], row["token_id"])
        if k != key:
            flush(key, buf)
            key, buf = k, []
        buf.append(row)
    flush(key, buf)
    rcon.close()
    con.commit()

    LOGGER.info(
        "positions=%d written=%d incomplete_offbook=%d unresolved=%d unknown_market=%d",
        stats["positions"], stats["written"], stats["incomplete"],
        stats["unresolved"], stats["no_market"],
    )
    for r in con.execute(
        "SELECT period, COUNT(*) n, SUM(resolved) res FROM positions GROUP BY period"
    ):
        LOGGER.info("  period %s: %d positions, %d scoreable", r["period"], r["n"], r["res"] or 0)
    db.log_event(con, JOB, "done", str(stats))
    con.close()


if __name__ == "__main__":
    sys.exit(main())
