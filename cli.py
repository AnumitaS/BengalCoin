from __future__ import annotations

import argparse
import json
from pathlib import Path
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from bengalcoin import BengalCoinChain, Wallet


def _parse_peers(raw_peers: str | None) -> list[str]:
    if not raw_peers:
        return []
    return [peer.strip() for peer in raw_peers.split(",") if peer.strip()]


def _http_json(method: str, url: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"

    req = Request(url, data=data, headers=headers, method=method)
    try:
        with urlopen(req, timeout=10) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else {}
    except HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code} from {url}: {body}") from exc
    except URLError as exc:
        raise RuntimeError(f"Failed to reach {url}: {exc.reason}") from exc


def cmd_node(args: argparse.Namespace) -> None:
    chain = BengalCoinChain(
        difficulty=args.difficulty,
        initial_reward=args.initial_reward,
        halving_interval=args.halving_interval,
        pending_ttl_seconds=args.pending_ttl,
        target_block_time=args.target_block_time,
        adjustment_interval=args.adjustment_interval,
    )
    node = BengalCoinNode(
        chain=chain,
        peers=_parse_peers(args.peers),
        persistence_path=args.persist,
        sync_interval_seconds=args.sync_interval,
    )
    start_background_server(node, host=args.host, port=args.port)
    print(f"BengalCoin node running at http://{args.host}:{args.port}")
    try:
        while True:
            time.sleep(86400)
    except KeyboardInterrupt:
        print("\nShutting down node.")
    finally:
        node.close()


def cmd_create_wallet(args: argparse.Namespace) -> None:
    wallet = Wallet()
    wallet_data = {
        "address": wallet.address,
        "public_key": wallet.public_key,
        "private_key": wallet.private_key,
    }
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(wallet_data, indent=2), encoding="utf-8")
    print(f"Saved wallet to {out_path}")
    print(f"Address:    {wallet.address}")
    print(f"Public Key: {wallet.public_key}")


def cmd_mine(args: argparse.Namespace) -> None:
    result = _http_json("POST", f"{args.node.rstrip('/')}/mine", {"miner_address": args.address})
    print(json.dumps(result, indent=2))


def cmd_send(args: argparse.Namespace) -> None:
    wallet_raw = json.loads(Path(args.sender_wallet).read_text(encoding="utf-8"))
    wallet = Wallet.from_private_hex(wallet_raw["private_key"])
    tx = wallet.sign_transaction(
        recipient=args.to,
        amount=args.amount,
        fee=args.fee,
        tx_nonce=args.nonce,
    )
    result = _http_json("POST", f"{args.node.rstrip('/')}/tx", tx)
    print(json.dumps(result, indent=2))


def cmd_sync(args: argparse.Namespace) -> None:
    result = _http_json("POST", f"{args.node.rstrip('/')}/sync", {})
    print(json.dumps(result, indent=2))


def cmd_balance(args: argparse.Namespace) -> None:
    addr = quote(args.address, safe="")
    result = _http_json("GET", f"{args.node.rstrip('/')}/balance/{addr}")
    print(json.dumps(result, indent=2))


def cmd_mempool(args: argparse.Namespace) -> None:
    result = _http_json("GET", f"{args.node.rstrip('/')}/mempool")
    print(json.dumps(result, indent=2))


def cmd_account(args: argparse.Namespace) -> None:
    addr = quote(args.address, safe="")
    result = _http_json("GET", f"{args.node.rstrip('/')}/account/{addr}")
    print(json.dumps(result, indent=2))


def cmd_info(args: argparse.Namespace) -> None:
    result = _http_json("GET", f"{args.node.rstrip('/')}/status")
    print(json.dumps(result, indent=2))


def cmd_status(args: argparse.Namespace) -> None:
    result = _http_json("GET", f"{args.node.rstrip('/')}/status")
    print(json.dumps(result, indent=2))


def cmd_block(args: argparse.Namespace) -> None:
    result = _http_json("GET", f"{args.node.rstrip('/')}/block/{args.index}")
    print(json.dumps(result, indent=2))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="BengalCoin (BGC) CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    node_parser = subparsers.add_parser("node", help="Start a BengalCoin HTTP node")
    node_parser.add_argument("--host", default="127.0.0.1")
    node_parser.add_argument("--port", type=int, default=8001)
    node_parser.add_argument("--peers", default="")
    node_parser.add_argument("--persist", default=None)
    node_parser.add_argument(
        "--sync-interval",
        type=float,
        default=None,
        help="Optional background peer sync interval in seconds (e.g., 5.0)",
    )
    node_parser.add_argument("--difficulty", type=int, default=2)
    node_parser.add_argument("--initial-reward", type=int, default=50)
    node_parser.add_argument("--halving-interval", type=int, default=10)
    node_parser.add_argument("--pending-ttl", type=float, default=300.0)
    node_parser.add_argument(
        "--target-block-time",
        type=float,
        default=10.0,
        help="Target seconds per block for dynamic difficulty adjustment",
    )
    node_parser.add_argument(
        "--adjustment-interval",
        type=int,
        default=5,
        help="Number of mined blocks between difficulty adjustments",
    )
    node_parser.set_defaults(func=cmd_node)

    wallet_parser = subparsers.add_parser("create-wallet", help="Create a new BGC wallet")
    wallet_parser.add_argument("--out", required=True, help="Output wallet JSON path")
    wallet_parser.set_defaults(func=cmd_create_wallet)

    mine_parser = subparsers.add_parser("mine", help="Mine a new block on a node")
    mine_parser.add_argument("--node", required=True, help="Target node base URL")
    mine_parser.add_argument("--address", required=True, help="Miner reward address")
    mine_parser.set_defaults(func=cmd_mine)

    send_parser = subparsers.add_parser("send", help="Sign and submit a BGC transaction")
    send_parser.add_argument("--node", required=True, help="Target node base URL")
    send_parser.add_argument("--from", dest="sender_wallet", required=True, help="Sender wallet JSON")
    send_parser.add_argument("--to", required=True, help="Recipient BGC address")
    send_parser.add_argument("--amount", type=int, required=True, help="Amount in BGC")
    send_parser.add_argument("--fee", type=int, default=0, help="Fee in BGC")
    send_parser.add_argument("--nonce", type=int, required=True, help="Sender transaction nonce")
    send_parser.set_defaults(func=cmd_send)

    sync_parser = subparsers.add_parser("sync", help="Sync node chain with peers")
    sync_parser.add_argument("--node", required=True, help="Target node base URL")
    sync_parser.set_defaults(func=cmd_sync)

    bal_parser = subparsers.add_parser("balance", help="Query confirmed and available BGC balance")
    bal_parser.add_argument("--node", required=True, help="Target node base URL")
    bal_parser.add_argument("--address", required=True, help="Account address")
    bal_parser.set_defaults(func=cmd_balance)

    mempool_parser = subparsers.add_parser(
        "mempool", help="Inspect pending transactions in the mempool"
    )
    mempool_parser.add_argument("--node", required=True, help="Target node base URL")
    mempool_parser.set_defaults(func=cmd_mempool)

    account_parser = subparsers.add_parser(
        "account", help="Inspect balance, nonces, and transaction history for an address"
    )
    account_parser.add_argument("--node", required=True, help="Target node base URL")
    account_parser.add_argument("--address", required=True, help="Account address")
    account_parser.set_defaults(func=cmd_account)

    info_parser = subparsers.add_parser("info", help="Query chain summary info")
    info_parser.add_argument("--node", required=True, help="Target node base URL")
    info_parser.set_defaults(func=cmd_info)

    status_parser = subparsers.add_parser("status", help="Query node runtime status")
    status_parser.add_argument("--node", required=True, help="Target node base URL")
    status_parser.set_defaults(func=cmd_status)

    block_parser = subparsers.add_parser("block", help="Inspect a block by index")
    block_parser.add_argument("--node", required=True, help="Target node base URL")
    block_parser.add_argument("--index", type=int, required=True, help="Block index")
    block_parser.set_defaults(func=cmd_block)

    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    if args.command == "node":
        global BengalCoinNode, start_background_server
        from node import BengalCoinNode, start_background_server
    args.func(args)


if __name__ == "__main__":
    main()
