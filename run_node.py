import argparse
import signal
import sys
import threading

from bengalcoin import BengalCoinChain
from node import BengalCoinNode, start_background_server


def main() -> None:
    parser = argparse.ArgumentParser(description="Run a persistent BengalCoin HTTP node")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host")
    parser.add_argument("--port", type=int, default=8001, help="Bind port")
    parser.add_argument("--peer", action="append", default=[], help="Peer base URL (repeatable)")
    parser.add_argument("--chain-file", default="node_8001_chain.json", help="JSON persistence path")
    parser.add_argument("--difficulty", type=int, default=2, help="PoW leading zero count")
    parser.add_argument("--reward", type=int, default=50, help="Initial block reward")
    parser.add_argument("--halving", type=int, default=10, help="Halving interval in blocks")
    args = parser.parse_args()

    chain = BengalCoinChain(
        difficulty=args.difficulty,
        initial_reward=args.reward,
        halving_interval=args.halving,
    )
    node = BengalCoinNode(chain, peers=args.peer, persistence_path=args.chain_file)
    server = start_background_server(node, args.host, args.port)

    stop_event = threading.Event()

    def _handle_stop(signum, frame) -> None:
        stop_event.set()

    signal.signal(signal.SIGINT, _handle_stop)
    signal.signal(signal.SIGTERM, _handle_stop)

    print(
        f"BengalCoin node listening on http://{args.host}:{args.port} "
        f"| chain file: {args.chain_file} | blocks: {len(node.chain.chain)} "
        f"| peers: {node.peers}"
    )
    print("Press Ctrl+C to stop.")

    try:
        while not stop_event.is_set():
            stop_event.wait(0.5)
    finally:
        server.shutdown()
        server.server_close()
        print("Node stopped.")
        sys.exit(0)


if __name__ == "__main__":
    main()
