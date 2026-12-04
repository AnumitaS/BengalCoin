from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
import time
from typing import Any
from urllib.error import URLError
from urllib.parse import urlparse
from urllib.request import ProxyHandler, Request, build_opener

from bengalcoin import COIN_NAME, TICKER, BengalCoinChain

_NO_PROXY_OPENER = build_opener(ProxyHandler({}))


class BengalCoinNode:
    """HTTP node wrapper around BengalCoinChain with peer gossip and sync."""

    def __init__(
        self,
        chain: BengalCoinChain,
        peers: list[str] | None = None,
        persistence_path: str | Path | None = None,
        sync_interval_seconds: float | None = None,
    ) -> None:
        self.chain = chain
        self.peers: list[str] = [p.rstrip("/") for p in (peers or []) if p]
        self.persistence_path: Path | None = (
            Path(persistence_path) if persistence_path is not None else None
        )
        self.sync_interval_seconds: float | None = (
            float(sync_interval_seconds)
            if sync_interval_seconds is not None and sync_interval_seconds > 0
            else None
        )
        self.lock = threading.RLock()
        self._stop_event = threading.Event()
        self._sync_thread: threading.Thread | None = None

        if self.persistence_path is not None and self.persistence_path.exists():
            loaded = BengalCoinChain.load_from_json(self.persistence_path)
            self.chain = loaded

        if self.sync_interval_seconds is not None and self.peers:
            self.start_background_sync()

    def start_background_sync(self) -> None:
        """Start periodic peer synchronization if an interval and peers are configured."""
        if self.sync_interval_seconds is None or not self.peers:
            return
        if self._sync_thread is not None and self._sync_thread.is_alive():
            return

        self._stop_event.clear()
        thread = threading.Thread(
            target=self._background_sync_loop,
            name="bengalcoin-bg-sync",
            daemon=True,
        )
        self._sync_thread = thread
        thread.start()

    def stop_background_sync(self, timeout: float = 2.0) -> None:
        """Stop the periodic background sync thread if running."""
        self._stop_event.set()
        thread = self._sync_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
        self._sync_thread = None

    def close(self) -> None:
        """Release background resources held by the node."""
        self.stop_background_sync()

    def _background_sync_loop(self) -> None:
        assert self.sync_interval_seconds is not None
        while not self._stop_event.wait(timeout=self.sync_interval_seconds):
            if not self.peers:
                continue
            try:
                self.sync_with_peers()
            except Exception:
                # Keep the background loop alive across transient peer/network issues.
                continue

    def _persist_if_configured(self) -> None:
        if self.persistence_path is not None:
            self.chain.save_to_json(self.persistence_path)

    def _get_json(self, url: str, timeout: float = 5.0) -> dict[str, Any] | None:
        req = Request(url, method="GET")
        try:
            with _NO_PROXY_OPENER.open(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except (URLError, TimeoutError, OSError, json.JSONDecodeError):
            return None

    def _post_json(
        self, url: str, payload: dict[str, Any], timeout: float = 5.0
    ) -> dict[str, Any] | None:
        data = json.dumps(payload).encode("utf-8")
        req = Request(
            url,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with _NO_PROXY_OPENER.open(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except (URLError, TimeoutError, OSError, json.JSONDecodeError):
            return None

    def broadcast_transaction(self, tx: dict[str, Any]) -> None:
        for peer in list(self.peers):
            self._post_json(f"{peer}/tx/receive", {"tx": tx})

    def broadcast_chain(self) -> None:
        with self.lock:
            chain_payload = self.chain.to_dict()
        for peer in list(self.peers):
            self._post_json(f"{peer}/chain/receive", {"chain_data": chain_payload})

    def accept_local_transaction(self, tx: dict[str, Any], propagate: bool = True) -> None:
        with self.lock:
            self.chain.add_transaction(tx)
            self._persist_if_configured()
        if propagate:
            self.broadcast_transaction(tx)

    def mine_and_broadcast(self, miner_address: str, propagate: bool = True) -> dict[str, Any]:
        with self.lock:
            block = self.chain.mine_pending_transactions(miner_address)
            self._persist_if_configured()
            chain_len = len(self.chain.chain)
        if propagate:
            self.broadcast_chain()
        return {
            "status": "mined",
            "block": block.to_dict(),
            "chain_length": chain_len,
        }

    def try_replace_chain(self, candidate_data: dict[str, Any]) -> bool:
        if not isinstance(candidate_data, dict):
            return False
        try:
            candidate = BengalCoinChain.from_dict(candidate_data)
        except (KeyError, TypeError, ValueError):
            return False

        if not candidate.chain or not candidate.is_chain_valid():
            return False

        with self.lock:
            if candidate.chain_id != self.chain.chain_id:
                return False
            if candidate.chain[0].hash != self.chain.chain[0].hash:
                return False
            if candidate.get_work() <= self.chain.get_work():
                return False

            self.chain.chain = candidate.chain
            self.chain.difficulty = candidate.difficulty
            pending_sigs = {
                tx.get("signature")
                for blk in self.chain.chain
                for tx in blk.transactions
                if tx.get("signature")
            }
            self.chain.pending_transactions = [
                tx
                for tx in self.chain.pending_transactions
                if tx.get("signature") not in pending_sigs
            ]
            self._persist_if_configured()
            return True

    def sync_with_peers(self) -> dict[str, Any]:
        adopted_from: list[str] = []
        for peer in list(self.peers):
            remote = self._get_json(f"{peer}/chain")
            if remote and self.try_replace_chain(remote):
                adopted_from.append(peer)
        with self.lock:
            chain_len = len(self.chain.chain)
        return {
            "status": "synced",
            "adopted_from": adopted_from,
            "chain_length": chain_len,
        }

    def get_status_payload(self) -> dict[str, Any]:
        with self.lock:
            latest = self.chain.chain[-1]
            return {
                "coin_name": COIN_NAME,
                "ticker": TICKER,
                "chain_id": self.chain.chain_id,
                "chain_length": len(self.chain.chain),
                "difficulty": self.chain.difficulty,
                "latest_block_index": latest.index,
                "latest_block_hash": latest.hash,
                "pending_transactions": len(self.chain.pending_transactions),
                "peers": list(self.peers),
                "persistence_enabled": self.persistence_path is not None,
                "sync_interval_seconds": self.sync_interval_seconds,
            }

    def get_mempool_payload(self) -> dict[str, Any]:
        with self.lock:
            pending = [dict(tx) for tx in self.chain.pending_transactions]
            return {
                "count": len(pending),
                "pending_transactions": pending,
            }

    def get_account_payload(self, address: str) -> dict[str, Any]:
        with self.lock:
            confirmed_balance = self.chain.get_confirmed_balance(address)
            available_balance = self.chain.get_available_balance(address)

            confirmed_nonces: list[int] = []
            pending_nonces: list[int] = []
            history: list[dict[str, Any]] = []

            for blk in self.chain.chain:
                for tx in blk.transactions:
                    sender = tx.get("sender")
                    recipient = tx.get("recipient")
                    if sender == address or recipient == address:
                        entry = dict(tx)
                        entry["status"] = "confirmed"
                        entry["block_index"] = blk.index
                        entry["block_hash"] = blk.hash
                        history.append(entry)
                    if sender == address and "tx_nonce" in tx:
                        try:
                            confirmed_nonces.append(int(tx["tx_nonce"]))
                        except (TypeError, ValueError):
                            pass

            for tx in self.chain.pending_transactions:
                sender = tx.get("sender")
                recipient = tx.get("recipient")
                if sender == address or recipient == address:
                    entry = dict(tx)
                    entry["status"] = "pending"
                    entry["block_index"] = None
                    entry["block_hash"] = None
                    history.append(entry)
                if sender == address and "tx_nonce" in tx:
                    try:
                        pending_nonces.append(int(tx["tx_nonce"]))
                    except (TypeError, ValueError):
                        pass

            all_used = sorted(set(confirmed_nonces) | set(pending_nonces))
            next_nonce = (max(all_used) + 1) if all_used else 1

            return {
                "address": address,
                "confirmed_BGC": confirmed_balance,
                "available_BGC": available_balance,
                "confirmed_nonces": sorted(set(confirmed_nonces)),
                "pending_nonces": sorted(set(pending_nonces)),
                "next_nonce": next_nonce,
                "transaction_count": len(history),
                "transactions": history,
            }


def make_handler(node: BengalCoinNode) -> type[BaseHTTPRequestHandler]:
    class BengalCoinHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, status_code: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json_body(self) -> dict[str, Any] | None:
            length_hdr = self.headers.get("Content-Length")
            if not length_hdr:
                return {}
            try:
                length = int(length_hdr)
            except ValueError:
                return None
            raw = self.rfile.read(max(0, length)).decode("utf-8")
            if not raw:
                return {}
            try:
                parsed = json.loads(raw)
                return parsed if isinstance(parsed, dict) else None
            except json.JSONDecodeError:
                return None

        def do_GET(self) -> None:
            parsed_url = urlparse(self.path)
            path = parsed_url.path

            if path == "/status":
                self._send_json(200, node.get_status_payload())
                return

            if path == "/mempool":
                self._send_json(200, node.get_mempool_payload())
                return

            if path == "/chain":
                with node.lock:
                    payload = node.chain.to_dict()
                self._send_json(200, payload)
                return

            parts = [p for p in path.strip("/").split("/") if p]
            if len(parts) == 2 and parts[0] == "block":
                try:
                    idx = int(parts[1])
                except ValueError:
                    self._send_json(400, {"error": "Block index must be an integer"})
                    return
                if idx < 0:
                    self._send_json(400, {"error": "Block index must be non-negative"})
                    return
                with node.lock:
                    if idx >= len(node.chain.chain):
                        self._send_json(404, {"error": f"Block {idx} not found"})
                        return
                    block_dict = node.chain.chain[idx].to_dict()
                self._send_json(200, block_dict)
                return

            if len(parts) == 2 and parts[0] == "balance":
                address = parts[1]
                with node.lock:
                    confirmed = node.chain.get_confirmed_balance(address)
                    available = node.chain.get_available_balance(address)
                self._send_json(
                    200,
                    {
                        "address": address,
                        "confirmed_BGC": confirmed,
                        "available_BGC": available,
                    },
                )
                return

            if len(parts) == 2 and parts[0] == "account":
                address = parts[1]
                self._send_json(200, node.get_account_payload(address))
                return

            self._send_json(404, {"error": "Not found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self._read_json_body()
            if body is None:
                self._send_json(400, {"error": "Invalid JSON body"})
                return

            if path == "/tx":
                try:
                    node.accept_local_transaction(body, propagate=True)
                except ValueError as exc:
                    self._send_json(400, {"error": str(exc)})
                    return
                self._send_json(202, {"status": "queued_and_broadcast"})
                return

            if path == "/tx/receive":
                tx = body.get("tx")
                if not isinstance(tx, dict):
                    self._send_json(400, {"error": "Missing tx object"})
                    return
                try:
                    node.accept_local_transaction(tx, propagate=False)
                except ValueError:
                    self._send_json(200, {"accepted": False})
                    return
                self._send_json(200, {"accepted": True})
                return

            if path == "/mine":
                miner_address = body.get("miner_address")
                if not miner_address or not isinstance(miner_address, str):
                    self._send_json(400, {"error": "miner_address is required"})
                    return
                try:
                    result = node.mine_and_broadcast(miner_address, propagate=True)
                except (ValueError, RuntimeError) as exc:
                    self._send_json(400, {"error": str(exc)})
                    return
                self._send_json(200, result)
                return

            if path == "/chain/receive":
                chain_data = body.get("chain_data")
                adopted = node.try_replace_chain(chain_data) if isinstance(chain_data, dict) else False
                with node.lock:
                    chain_len = len(node.chain.chain)
                self._send_json(200, {"adopted": adopted, "chain_length": chain_len})
                return

            if path == "/sync":
                result = node.sync_with_peers()
                self._send_json(200, result)
                return

            self._send_json(404, {"error": "Not found"})

    return BengalCoinHandler


def start_background_server(
    node: BengalCoinNode, host: str = "127.0.0.1", port: int = 8001
) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((host, port), make_handler(node))
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def wait_for_node(base_url: str, timeout_seconds: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout_seconds
    url = f"{base_url.rstrip('/')}/status"
    while time.monotonic() < deadline:
        req = Request(url, method="GET")
        try:
            with _NO_PROXY_OPENER.open(req, timeout=1.0) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.05)
    return False
