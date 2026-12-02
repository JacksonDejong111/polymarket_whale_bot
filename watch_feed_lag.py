"""Catch fills on chain, then time how long the trades feed takes to publish them.

Everything else has been indirect. The ledger says two thirds of copied fills were
already minutes old when the feed showed them, but that could be the feed
publishing late or the bot looking late. This settles it: watch Polygon for the
followed wallets' fills as they land, then poll the same feed the bot polls until
each one appears, and record the gap.

The maker/taker split matters twice over. The data API returns TAKER fills only,
so a maker fill would look like an infinitely late publication when it is really
an invisible one -- and those are counted separately here. They are also the
second reason to consider reading the chain: a maker fill is a real position the
wallet took that the bot cannot currently see at all.

A fill's taker row is the one whose taker topic is the exchange contract itself;
every other row in that transaction is a maker fill. That rule was verified on
chain in the research pipeline, not guessed.

    python watch_feed_lag.py --minutes 25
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
EXCHANGES = {x.lower() for x in config.V1_EXCHANGES + config.V2_EXCHANGES}


def rpc(method, params):
    last = None
    for url in config.RPC_ENDPOINTS:
        try:
            req = urllib.request.Request(
                url, data=json.dumps({"jsonrpc": "2.0", "method": method,
                                      "params": params, "id": 1}).encode(),
                headers={"Content-Type": "application/json", "User-Agent": "watch/1.0"})
            with urllib.request.urlopen(req, timeout=25) as r:
                d = json.loads(r.read().decode())
            if "error" in d:
                last = d["error"]
                continue
            return d.get("result")
        except Exception as e:
            last = e
    raise RuntimeError(f"every RPC failed: {last}")


def feed(wallet, limit=50):
    url = f"{config.DATA_API}/trades?" + urllib.parse.urlencode({"user": wallet, "limit": limit})
    req = urllib.request.Request(url, headers={"User-Agent": "watch/1.0"})
    with urllib.request.urlopen(req, timeout=20) as r:
        d = json.loads(r.read().decode())
    return d if isinstance(d, list) else []


def topic_of(addr):
    return "0x" + "0" * 24 + addr.lower().replace("0x", "")


def wallet_of(topic):
    return "0x" + topic[-40:].lower()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=25)
    ap.add_argument("--every", type=int, default=12, help="seconds between chain polls")
    a = ap.parse_args()

    wallets = [w.lower() for w in json.loads(WALLETS_FILE.read_text())]
    watched = {topic_of(w) for w in wallets}
    head = int(rpc("eth_blockNumber", []), 16)
    print(f"watching {len(wallets)} wallets from block {head:,} for {a.minutes:.0f} minutes\n")

    pending = {}     # tx hash -> {wallet, seen_ts, block_ts, kind}
    done = []
    blocks = {}
    stop = time.time() + a.minutes * 60
    last = head

    while time.time() < stop:
        try:
            now = int(rpc("eth_blockNumber", []), 16)
            logs = []
            for idx in (config.TOPIC_INDEX_MAKER, config.TOPIC_INDEX_TAKER):
                topics = [TOPICS, None, None, None][:idx + 1]
                topics[idx] = sorted(watched)
                logs += rpc("eth_getLogs", [{"fromBlock": hex(last + 1), "toBlock": hex(now),
                                             "topics": topics}]) or []
            last = now
        except Exception as e:
            print(f"  chain poll failed: {str(e)[:70]}")
            time.sleep(a.every)
            continue

        for lg in logs:
            if lg["address"].lower() not in EXCHANGES:
                continue
            tx = lg["transactionHash"]
            maker, taker = lg["topics"][2], lg["topics"][3]
            # The aggressive row names the exchange as taker; its maker field is
            # the wallet that crossed. Every other row is a resting maker fill.
            if taker.lower()[-40:] in {e[-40:] for e in EXCHANGES}:
                w, kind = wallet_of(maker), "taker"
            elif maker in watched:
                w, kind = wallet_of(maker), "maker"
            elif taker in watched:
                w, kind = wallet_of(taker), "taker"
            else:
                continue
            if w not in wallets or (tx, w) in pending:
                continue
            bn = lg["blockNumber"]
            if bn not in blocks:
                try:
                    blocks[bn] = int(rpc("eth_getBlockByNumber", [bn, False])["timestamp"], 16)
                except Exception:
                    blocks[bn] = int(time.time())
            pending[(tx, w)] = {"wallet": w, "block_ts": blocks[bn], "kind": kind,
                                "first_seen": time.time()}
            print(f"  chain: {kind:<5} fill by {w[:10]} at block {int(bn, 16):,} "
                  f"({time.time() - blocks[bn]:.0f}s ago)")

        # Has the feed caught up with anything we are waiting on?
        for w in {v["wallet"] for v in pending.values()}:
            try:
                rows = feed(w)
            except Exception:
                continue
            seen = {str(r.get("transactionHash")) for r in rows}
            for key in [k for k in pending if k[1] == w and k[0] in seen]:
                info = pending.pop(key)
                lag = time.time() - info["block_ts"]
                done.append((info["kind"], lag))
                print(f"  feed : {info['kind']:<5} fill by {w[:10]} published "
                      f"{lag:.0f}s after the block")
        time.sleep(a.every)

    print("\n---- result ----")
    taker = sorted(l for k, l in done if k == "taker")
    if taker:
        print(f"{len(taker)} taker fill(s) published: fastest {taker[0]:.0f}s, "
              f"median {taker[len(taker) // 2]:.0f}s, slowest {taker[-1]:.0f}s after the block")
    else:
        print("no taker fill was both seen on chain and published during the window")
    still = [v for v in pending.values()]
    for kind in ("taker", "maker"):
        k = [v for v in still if v["kind"] == kind]
        if k:
            oldest = max(time.time() - v["block_ts"] for v in k)
            print(f"{len(k)} {kind} fill(s) still unpublished after up to {oldest:.0f}s"
                  + (" -- maker fills never appear in this feed" if kind == "maker" else ""))
    print("\nA chain trigger would act at the block: subtract nothing. The numbers above are")
    print("what the bot currently waits through before it can even see the trade.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
