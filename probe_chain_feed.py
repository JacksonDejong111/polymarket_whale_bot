"""Is the chain faster than the trades feed, and by how much?

The live ledger says the bot's own loop is not the delay: in two thirds of polls
the freshest fill was already more than two minutes old when the data API
published it. Every one of those fills was an OrderFilled log on Polygon seconds
after it happened, with the maker and the taker as indexed topics -- which is how
the research pipeline collected fills in the first place.

This measures the gap directly. For each followed wallet it finds the newest fill
on chain and the newest fill the data API will admit to, and prints the
difference. That difference is the latency a chain-driven trigger would remove,
and nothing else here is worth building until it is known.

It also checks the one lookup a chain trigger would still need: an OrderFilled
log names a token, not a market, so the bot would have to turn a token id into a
market (for the title, the slug and the prop filter) before deciding to copy.

    python probe_chain_feed.py
    python probe_chain_feed.py --blocks 3000
"""

import argparse
import json
import sys
import time
import urllib.parse
import urllib.request

import config

WALLETS_FILE = config.ROOT / "papertrader" / "wallets.json"
TOPICS = [config.TOPIC_ORDER_FILLED_V1, config.TOPIC_ORDER_FILLED_V2]


def rpc(method, params):
    last = None
    for url in config.RPC_ENDPOINTS:
        try:
            req = urllib.request.Request(
                url, data=json.dumps({"jsonrpc": "2.0", "method": method,
                                      "params": params, "id": 1}).encode(),
                headers={"Content-Type": "application/json", "User-Agent": "probe/1.0"})
            with urllib.request.urlopen(req, timeout=30) as r:
                d = json.loads(r.read().decode())
            if "error" in d:
                last = d["error"]
                continue
            return d.get("result")
        except Exception as e:
            last = e
    raise RuntimeError(f"every RPC failed: {last}")


def get_json(url, params=None):
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "probe/1.0"})
    with urllib.request.urlopen(req, timeout=25) as r:
        return json.loads(r.read().decode())


def topic_for(wallet):
    return "0x" + "0" * 24 + wallet.lower().replace("0x", "")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--blocks", type=int, default=2000, help="how far back to scan (~2s a block)")
    a = ap.parse_args()

    wallets = [w.lower() for w in json.loads(WALLETS_FILE.read_text())]
    now = time.time()
    head = rpc("eth_getBlockByNumber", ["latest", False])
    head_n = int(head["number"], 16)
    head_ts = int(head["timestamp"], 16)
    print(f"chain head   block {head_n:,}  {now - head_ts:.0f}s old")
    lo = head_n - a.blocks
    print(f"scanning     {a.blocks:,} blocks (~{a.blocks * 2 / 3600:.1f}h) for "
          f"{len(wallets)} wallets\n")

    print(f"{'wallet':<14}{'newest on chain':>18}{'newest in the feed':>22}{'feed is behind by':>20}")
    gaps = []
    for w in wallets:
        best = None
        for idx in (config.TOPIC_INDEX_MAKER, config.TOPIC_INDEX_TAKER):
            topics = [TOPICS, None, None, None][:idx + 1]
            topics[idx] = topic_for(w)
            try:
                logs = rpc("eth_getLogs", [{"fromBlock": hex(lo), "toBlock": "latest",
                                            "topics": topics}])
            except Exception as e:
                print(f"{w[:10]:<14}  chain query failed: {str(e)[:50]}")
                logs = []
            for lg in logs or []:
                if lg["address"].lower() not in {x.lower() for x in
                                                 config.V1_EXCHANGES + config.V2_EXCHANGES}:
                    continue
                bn = int(lg["blockNumber"], 16)
                if best is None or bn > best:
                    best = bn
        chain_ts = None
        if best is not None:
            blk = rpc("eth_getBlockByNumber", [hex(best), False])
            chain_ts = int(blk["timestamp"], 16)

        try:
            rows = get_json(f"{config.DATA_API}/trades", {"user": w, "limit": 1})
            feed_ts = int(rows[0]["timestamp"]) if isinstance(rows, list) and rows else None
        except Exception:
            feed_ts = None

        c = f"{now - chain_ts:.0f}s ago" if chain_ts else "nothing found"
        f = f"{now - feed_ts:.0f}s ago" if feed_ts else "nothing"
        gap = ""
        if chain_ts and feed_ts and chain_ts > feed_ts:
            gaps.append(chain_ts - feed_ts)
            gap = f"{chain_ts - feed_ts}s"
        elif chain_ts and feed_ts:
            gap = "level"
        print(f"{w[:10]:<14}{c:>18}{f:>22}{gap:>20}")

    if gaps:
        gaps.sort()
        print(f"\n{len(gaps)} wallet(s) had a fill on chain the feed had not published yet; "
              f"median {gaps[len(gaps) // 2]}s behind, worst {gaps[-1]}s")
    else:
        print("\nno wallet had an unpublished fill at this moment -- run it again while they "
              "are trading, or widen --blocks")

    print("\nTOKEN -> MARKET, the lookup a chain trigger still needs")
    sample = None
    try:
        rows = get_json(f"{config.DATA_API}/trades", {"user": wallets[0], "limit": 1})
        sample = str(rows[0]["asset"]) if rows else None
    except Exception:
        pass
    if not sample:
        print("  no recent fill to test with")
        return 0
    for name, url, params in (
            ("gamma clob_token_ids", f"{config.GAMMA_API}/markets",
             {"clob_token_ids": sample, "limit": 1}),
            ("clob book (token only)", f"{config.CLOB_API}/book", {"token_id": sample})):
        try:
            d = get_json(url, params)
            ok = bool(d) and (not isinstance(d, list) or len(d) > 0)
            detail = ""
            if isinstance(d, list) and d:
                detail = f" -> {str(d[0].get('question'))[:50]}"
            elif isinstance(d, dict):
                detail = f" -> keys {', '.join(sorted(d.keys())[:6])}"
            print(f"  {name:<24}{'works' if ok else 'empty'}{detail}")
        except Exception as e:
            print(f"  {name:<24}failed: {str(e)[:60]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
