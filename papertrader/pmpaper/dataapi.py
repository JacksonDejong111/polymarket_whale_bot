"""Polymarket's data API, version 2.

Version 1 was retired on 2026-11-02 and every route now answers 410. Version 2
wraps rows in {"data": [...], "pagination": {...}}, names fields in snake_case,
and pages by cursor only -- sending `offset` is a 400. Rows are translated back
to the version 1 names the rest of the bot was written against, so a fill or a
position looks exactly as it did before and the ledger's dedup keys, built from
those fields, do not change.

/v2/trades still returns TAKER fills only, the half the strategy was validated
on. Checked on chain on 2026-11-06 against the four wallets on the resting side
of one of 0xf3ce7f04's trades: /v2/trades left the fill out for all four, and
/v2/activity included it for all four. The poller must stay on /trades.
"""

import config
from pmpaper import http

BASE = config.DATA_API + "/v2"

_TRADE = {
    "proxy_wallet": "proxyWallet",
    "token_id": "asset",
    "condition_id": "conditionId",
    "transaction_hash": "transactionHash",
    "event_slug": "eventSlug",
    "outcome_index": "outcomeIndex",
    "profile_image": "profileImage",
}
_POSITION = dict(_TRADE, **{
    "current_size": "size",
    "avg_price": "avgPrice",
    "current_price": "curPrice",
    "current_value": "currentValue",
    "entry_cost_usdc": "initialValue",
    "end_date": "endDate",
})


def _v1(row, names):
    out = dict(row)
    for new, old in names.items():
        if new in row:
            out[old] = row[new]
    return out


def _page(d):
    if not isinstance(d, dict):
        raise ValueError(f"unexpected data API response: {str(d)[:120]}")
    return d.get("data") or [], (d.get("pagination") or {}).get("next_cursor")


def _walk(path, params, pages, names, **kw):
    out, cursor = [], None
    for _ in range(max(1, pages)):
        q = dict(params)
        if cursor:
            q["cursor"] = cursor
        rows, cursor = _page(http.get_json(f"{BASE}/{path}", q, **kw))
        out.extend(_v1(r, names) for r in rows)
        if not cursor:
            break
    return out


def trades(params, pages=1, **kw):
    """Taker fills, newest first, following the cursor for up to `pages` pages.
    Filter with user=, condition=, start= and end= (epoch seconds)."""
    return _walk("trades", params, pages, _TRADE, **kw)


def positions(user, page_size, pages, **kw):
    """Everything a wallet holds, including redeemable positions it has not
    claimed."""
    return _walk("positions", {"user": user, "limit": page_size}, pages, _POSITION, **kw)
