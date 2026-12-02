"""How much of what these wallets do can the bot not see?

The data API returns TAKER fills only. That was accepted early as a scope
decision -- a resting maker order is not something a follower can act on anyway --
but it was never measured on the wallets actually being followed, and the chain
probe caught a maker fill the feed will never publish.

It matters twice. Any maker fill is a position the wallet took that the bot never
learns about, so the copied book is a subset of their real book and the bench is
reading a partial record. And it changes the case for reading fills from the
chain: if the invisible share is large, a chain trigger buys coverage as well as
speed, which is a different argument from latency alone.

A fill's taker row is the one whose taker topic is the exchange contract itself;
every other row in that transaction is a maker fill. That rule was verified on
chain in the research pipeline. Only rows where the wallet is the MAKER topic are
counted, so a wallet is never counted twice for the same match.

    python probe_maker_share.py --days 3
"""

import argparse
import json
import sys
import time
import urllib.request

import config

WALLETS_FILE = config.ROOT / "papertrader" / "wallets.json"
TOPICS = [config.TOPIC_ORDER_FILLED_V1, config.TOPIC_ORDER_FILLED_V2]
EXCHANGES = {x.lower() for x in config.V1_EXCHANGES + config.V2_EXCHANGES}


def rpc(method, params):
    last = None
    for url in config.RPC_ENDPOINTS:
        try:
            req = urllib.request.Request(
                url, data=json.dumps({"jsonrpc": "2.0", "method": method,
                                      "params": params, "id": 1}).encode(),
                headers={"Content-Type": "application/json", "User-Agent": "probe/1.0"})
            with urllib.request.urlopen(req, timeout=40) as r:
                d = json.loads(r.read().decode())
            if "error" in d:
                last = d["error"]
                continue
            return d.get("result")
        except Exception as e:
            last = e
    raise RuntimeError(f"every RPC failed: {last}")


def topic_of(addr):
    return "0x" + "0" * 24 + addr.lower().replace("0x", "")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=float, default=3)
    a = ap.parse_args()

    wallets = [w.lower() for w in json.loads(WALLETS_FILE.read_text())]
    by_topic = {topic_of(w): w for w in wallets}
    head = int(rpc("eth_blockNumber", []), 16)
    span = int(a.days * config.BLOCKS_PER_DAY)
    lo = head - span
    span_blocks = config.RPC_MAX_BLOCK_SPAN
    print(f"scanning {span:,} blocks (~{a.days:.1f} days) to head {head:,} "
          f"for {len(wallets)} wallets\n")

    tally = {w: {"taker": 0, "maker": 0} for w in wallets}
    start = lo
    chunks = 0
    while start < head:
        end = min(start + span_blocks - 1, head)
        try:
            logs = rpc("eth_getLogs", [{"fromBlock": hex(start), "toBlock": hex(end),
                                        "topics": [TOPICS, None, sorted(by_topic)]}]) or []
        except Exception as e:
            print(f"  blocks {start:,}-{end:,} failed: {str(e)[:60]}")
            start = end + 1
            continue
        for lg in logs:
            if lg["address"].lower() not in EXCHANGES:
                continue
            w = by_topic.get(lg["topics"][2].lower())
            if not w:
                continue
            taker_topic = lg["topics"][3].lower()
            is_taker = taker_topic[-40:] in {e[-40:] for e in EXCHANGES}
            tally[w]["taker" if is_taker else "maker"] += 1
        chunks += 1
        if chunks % 5 == 0:
            print(f"  ...{end - lo:,} blocks scanned")
        start = end + 1

    print(f"\n{'wallet':<14}{'taker fills':>13}{'maker fills':>13}{'invisible':>12}")
    tot_t = tot_m = 0
    for w in wallets:
        t, m = tally[w]["taker"], tally[w]["maker"]
        tot_t += t
        tot_m += m
        share = f"{m / (t + m):.0%}" if (t + m) else "-"
        print(f"{w[:10]:<14}{t:>13,}{m:>13,}{share:>12}")
    total = tot_t + tot_m
    print(f"{'':14}{tot_t:>13,}{tot_m:>13,}"
          f"{(f'{tot_m / total:.0%}' if total else '-'):>12}")
    if total:
        print(f"\n{tot_m:,} of {total:,} fills ({tot_m / total:.0%}) are maker fills the trades "
              f"feed never publishes.")
        print("A high share means a chain trigger buys coverage, not just speed. A low one means")
        print("the feed already sees nearly everything these wallets do.")
    else:
        print("\nno fills at all in this window -- widen --days")
    return 0


if __name__ == "__main__":
    sys.exit(main())
