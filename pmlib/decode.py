"""Decode OrderFilled logs from both exchange generations into one fill shape.

Verified against live logs from both eras. The uniform rule, confirmed on a
65-row V1 match and a 21-row V2 match:

  wallet   = topics[2]  (the "maker" field -- always the wallet the row is about)
  is_maker = topics[3] != the emitting contract's own address

The taker of a match gets one aggregate row whose `taker` field is the exchange
contract itself; every other row in the transaction is a resting maker fill.
Because the sentinel is the emitting address, the same comparison works for the
V1 exchange, the V1 neg-risk exchange, and the V2 exchange without a lookup
table. `fee` is read per row, so the V1/V2 difference in who pays needs no
assumption (V1 charged makers too; V2 is taker-only in the schedules seen).
"""

import config

SCALE = 10 ** config.USDC_DECIMALS


def _addr(topic):
    return "0x" + topic[-40:].lower()


def _words(data):
    d = data[2:] if data.startswith("0x") else data
    return [int(d[i:i + 64], 16) for i in range(0, len(d), 64)]


def decode_v1(logrow):
    """V1: OrderFilled(bytes32,address,address,uint256,uint256,uint256,uint256,uint256)
    data = makerAssetId, takerAssetId, makerAmountFilled, takerAmountFilled, fee
    makerAssetId == 0 means the wallet paid collateral, i.e. it was buying."""
    w = _words(logrow["data"])
    if len(w) != 5:
        raise ValueError(f"v1 OrderFilled expected 5 data words, got {len(w)}")
    maker_asset, taker_asset, maker_amt, taker_amt, fee = w
    if maker_asset == 0:
        side, token_id = "BUY", taker_asset
        usdc, shares = maker_amt, taker_amt
    else:
        side, token_id = "SELL", maker_asset
        usdc, shares = taker_amt, maker_amt
    return _pack(logrow, side, token_id, usdc, shares, fee, "v1")


def decode_v2(logrow):
    """V2: OrderFilled(bytes32,address,address,uint8,uint256,uint256,uint256,uint256,bytes32,bytes32)
    data = side, tokenId, makerAmountFilled, takerAmountFilled, fee, builder, metadata
    side is the wallet's own side: 0 BUY, 1 SELL."""
    w = _words(logrow["data"])
    if len(w) != 7:
        raise ValueError(f"v2 OrderFilled expected 7 data words, got {len(w)}")
    side_i, token_id, maker_amt, taker_amt, fee = w[0], w[1], w[2], w[3], w[4]
    if side_i == 0:
        side, usdc, shares = "BUY", maker_amt, taker_amt
    elif side_i == 1:
        side, usdc, shares = "SELL", taker_amt, maker_amt
    else:
        raise ValueError(f"unexpected side {side_i}")
    return _pack(logrow, side, token_id, usdc, shares, fee, "v2")


def _pack(logrow, side, token_id, usdc_raw, shares_raw, fee_raw, version):
    shares = shares_raw / SCALE
    usdc = usdc_raw / SCALE
    if shares <= 0:
        return None
    price = usdc / shares
    if not (0.0 < price <= 1.0):
        # outside the valid probability range -- do not silently keep it
        return None
    emitter = logrow["address"].lower()
    return {
        "wallet": _addr(logrow["topics"][2]),
        "counterparty": _addr(logrow["topics"][3]),
        "is_maker": int(_addr(logrow["topics"][3]) != emitter),
        "token_id": str(token_id),
        "side": side,
        "size": shares,
        "price": price,
        "usdc": usdc,
        "fee": fee_raw / SCALE,
        "tx_hash": logrow["transactionHash"],
        "block": int(logrow["blockNumber"], 16),
        "log_index": int(logrow["logIndex"], 16),
        "exchange_version": version,
        "emitter": emitter,
    }


def decode(logrow):
    t0 = logrow["topics"][0]
    if t0 == config.TOPIC_ORDER_FILLED_V1:
        return decode_v1(logrow)
    if t0 == config.TOPIC_ORDER_FILLED_V2:
        return decode_v2(logrow)
    return None
