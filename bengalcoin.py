from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import time
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

COIN_NAME = "BengalCoin"
TICKER = "BGC"
DEFAULT_CHAIN_ID = "bengalcoin-devnet-1"


def _canonical_tx_payload(tx: dict[str, Any]) -> bytes:
    """Serialize transaction fields covered by the Ed25519 signature."""
    payload = {
        "sender": tx["sender"],
        "recipient": tx["recipient"],
        "amount": tx["amount"],
        "fee": tx.get("fee", 0),
        "currency": tx.get("currency", TICKER),
        "tx_nonce": tx["tx_nonce"],
        "timestamp": tx["timestamp"],
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


def address_from_public_key_hex(public_key_hex: str) -> str:
    """Derive a deterministic bgc1... address from a hex-encoded Ed25519 public key."""
    pub_bytes = bytes.fromhex(public_key_hex)
    digest = hashlib.sha256(pub_bytes).hexdigest()
    return f"bgc1{digest[:32]}"


def verify_transaction_signature(tx: dict[str, Any]) -> bool:
    """Verify Ed25519 signature and sender address binding for a transaction."""
    if tx.get("sender") == "COINBASE":
        return True
    try:
        public_key_hex = tx["public_key"]
        signature_hex = tx["signature"]
        sender_addr = tx["sender"]
        if address_from_public_key_hex(public_key_hex) != sender_addr:
            return False
        pub_key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key_hex))
        pub_key.verify(bytes.fromhex(signature_hex), _canonical_tx_payload(tx))
        return True
    except (KeyError, ValueError, TypeError, InvalidSignature):
        return False


class Wallet:
    """Ed25519 wallet for signing BengalCoin (BGC) transactions."""

    def __init__(self, signing_key: Ed25519PrivateKey | None = None) -> None:
        self._signing_key = signing_key if signing_key is not None else Ed25519PrivateKey.generate()
        self._verifying_key = self._signing_key.public_key()

    @classmethod
    def from_private_hex(cls, private_key_hex: str) -> Wallet:
        key = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(private_key_hex))
        return cls(signing_key=key)

    @property
    def private_key(self) -> str:
        raw = self._signing_key.private_bytes_raw()
        return raw.hex()

    @property
    def public_key(self) -> str:
        raw = self._verifying_key.public_bytes_raw()
        return raw.hex()

    @property
    def address(self) -> str:
        return address_from_public_key_hex(self.public_key)

    def sign_transaction(
        self,
        recipient: str,
        amount: int,
        tx_nonce: int,
        fee: int = 0,
        currency: str = TICKER,
        timestamp: float | None = None,
    ) -> dict[str, Any]:
        if not isinstance(amount, int) or isinstance(amount, bool) or amount <= 0:
            raise ValueError("amount must be a positive integer")
        if not isinstance(fee, int) or isinstance(fee, bool) or fee < 0:
            raise ValueError("fee must be a non-negative integer")
        if not isinstance(tx_nonce, int) or isinstance(tx_nonce, bool) or tx_nonce <= 0:
            raise ValueError("tx_nonce must be a positive integer")
        if not recipient:
            raise ValueError("recipient is required")

        tx_unsigned: dict[str, Any] = {
            "sender": self.address,
            "public_key": self.public_key,
            "recipient": recipient,
            "amount": amount,
            "fee": fee,
            "currency": currency,
            "tx_nonce": tx_nonce,
            "timestamp": time.time() if timestamp is None else timestamp,
        }
        sig_hex = self._signing_key.sign(_canonical_tx_payload(tx_unsigned)).hex()
        return {**tx_unsigned, "signature": sig_hex}


@dataclass
class Block:
    index: int
    timestamp: float
    transactions: list[dict[str, Any]]
    previous_hash: str
    nonce: int = 0
    difficulty: int = 2
    hash: str = field(default="")

    def __post_init__(self) -> None:
        if not self.hash:
            self.hash = self.compute_hash()

    def compute_hash(self) -> str:
        block_header = {
            "index": self.index,
            "timestamp": self.timestamp,
            "transactions": self.transactions,
            "previous_hash": self.previous_hash,
            "nonce": self.nonce,
            "difficulty": self.difficulty,
        }
        encoded = json.dumps(block_header, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "timestamp": self.timestamp,
            "transactions": self.transactions,
            "previous_hash": self.previous_hash,
            "nonce": self.nonce,
            "difficulty": self.difficulty,
            "hash": self.hash,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Block:
        return cls(
            index=int(data["index"]),
            timestamp=float(data["timestamp"]),
            transactions=list(data.get("transactions", [])),
            previous_hash=str(data["previous_hash"]),
            nonce=int(data.get("nonce", 0)),
            difficulty=int(data.get("difficulty", 2)),
            hash=str(data.get("hash", "")),
        )


class BengalCoinChain:
    """Persistent Proof-of-Work ledger for BengalCoin (BGC)."""

    def __init__(
        self,
        difficulty: int = 2,
        initial_reward: int = 50,
        halving_interval: int = 10,
        pending_ttl_seconds: float = 300.0,
        chain_id: str = DEFAULT_CHAIN_ID,
        target_block_time: float = 10.0,
        adjustment_interval: int = 5,
    ) -> None:
        self.difficulty = max(1, int(difficulty))
        self.initial_reward = initial_reward
        self.halving_interval = halving_interval
        self.pending_ttl_seconds = pending_ttl_seconds
        self.chain_id = chain_id
        self.target_block_time = float(target_block_time)
        self.adjustment_interval = int(adjustment_interval)
        self.pending_transactions: list[dict[str, Any]] = []
        self.chain: list[Block] = [self._create_genesis_block()]

    @staticmethod
    def _create_genesis_block() -> Block:
        return Block(
            index=0,
            timestamp=1700000000.0,
            transactions=[],
            previous_hash="0" * 64,
            nonce=0,
            difficulty=2,
        )

    @staticmethod
    def chain_work(blocks: list[Block]) -> int:
        """Compute cumulative Proof-of-Work across a list of blocks."""
        return sum(16 ** max(0, int(blk.difficulty)) for blk in blocks)

    def get_work(self) -> int:
        """Return cumulative Proof-of-Work for the current chain."""
        return self.chain_work(self.chain)

    def get_next_difficulty(self) -> int:
        """Adjust difficulty based on actual vs. target block time over adjustment_interval."""
        current_diff = max(1, int(self.difficulty))
        if self.adjustment_interval <= 0:
            return current_diff

        current_len = len(self.chain)
        # Adjust only after a full interval of mined blocks past genesis (index 0)
        if current_len <= self.adjustment_interval or (current_len - 1) % self.adjustment_interval != 0:
            return current_diff

        recent_start = self.chain[-1 - self.adjustment_interval]
        latest = self.chain[-1]
        elapsed = max(0.001, float(latest.timestamp) - float(recent_start.timestamp))
        expected = max(0.001, float(self.target_block_time) * self.adjustment_interval)

        if elapsed < expected * 0.5:
            return current_diff + 1
        if elapsed > expected * 2.0:
            return max(1, current_diff - 1)
        return current_diff

    @staticmethod
    def _tx_fee(tx: dict[str, Any]) -> int:
        fee = tx.get("fee", 0)
        if not isinstance(fee, int) or isinstance(fee, bool) or fee < 0:
            raise ValueError("Transaction fee must be a non-negative integer")
        return fee

    @staticmethod
    def _tx_amount(tx: dict[str, Any]) -> int:
        amount = tx.get("amount")
        if not isinstance(amount, int) or isinstance(amount, bool) or amount <= 0:
            raise ValueError("Transaction amount must be a positive integer")
        return amount

    def get_mining_reward(self, block_height: int) -> int:
        if self.halving_interval <= 0:
            return self.initial_reward
        halvings = max(0, block_height // self.halving_interval)
        return self.initial_reward >> min(halvings, 62)

    def prune_expired_pending(self, now: float | None = None) -> None:
        if self.pending_ttl_seconds <= 0:
            return
        current_time = time.time() if now is None else now
        self.pending_transactions = [
            tx
            for tx in self.pending_transactions
            if (current_time - float(tx.get("timestamp", current_time))) <= self.pending_ttl_seconds
        ]

    @staticmethod
    def _confirmed_balance_in_blocks(blocks: list[Block], address: str) -> int:
        balance = 0
        for blk in blocks:
            for tx in blk.transactions:
                sender = tx.get("sender")
                recipient = tx.get("recipient")
                if sender == "COINBASE":
                    if recipient == address:
                        balance += int(tx.get("amount", 0))
                    continue

                amount = int(tx.get("amount", 0))
                fee = int(tx.get("fee", 0))
                if sender == address:
                    balance -= amount + fee
                if recipient == address:
                    balance += amount
        return balance

    def get_confirmed_balance(self, address: str) -> int:
        return self._confirmed_balance_in_blocks(self.chain, address)

    def get_available_balance(self, address: str) -> int:
        self.prune_expired_pending()
        confirmed = self.get_confirmed_balance(address)
        outgoing_committed = 0
        for tx in self.pending_transactions:
            if tx.get("sender") == address:
                outgoing_committed += int(tx.get("amount", 0)) + int(tx.get("fee", 0))
        return confirmed - outgoing_committed

    def _used_nonces_for_sender(self, sender: str) -> set[int]:
        used: set[int] = set()
        for blk in self.chain:
            for tx in blk.transactions:
                if tx.get("sender") == sender and tx.get("tx_nonce") is not None:
                    used.add(int(tx["tx_nonce"]))
        for tx in self.pending_transactions:
            if tx.get("sender") == sender and tx.get("tx_nonce") is not None:
                used.add(int(tx["tx_nonce"]))
        return used

    def add_transaction(self, tx: dict[str, Any]) -> None:
        self.prune_expired_pending()

        if not isinstance(tx, dict):
            raise ValueError("Transaction must be a dictionary")
        if tx.get("sender") == "COINBASE":
            raise ValueError("Cannot manually submit COINBASE transaction")
        if not verify_transaction_signature(tx):
            raise ValueError("Invalid transaction signature or sender address")

        amount = self._tx_amount(tx)
        fee = self._tx_fee(tx)
        sender = tx["sender"]
        recipient = tx["recipient"]
        if not recipient:
            raise ValueError("Recipient is required")

        tx_nonce = tx.get("tx_nonce")
        if not isinstance(tx_nonce, int) or isinstance(tx_nonce, bool) or tx_nonce <= 0:
            raise ValueError("tx_nonce must be a positive integer")

        if tx_nonce in self._used_nonces_for_sender(sender):
            raise ValueError(f"Duplicate tx_nonce {tx_nonce} for sender {sender}")

        total_spend = amount + fee
        if self.get_available_balance(sender) < total_spend:
            raise ValueError(
                f"Insufficient available balance for {sender}: need {total_spend} BGC (amount + fee)"
            )

        sig = tx.get("signature")
        if sig and any(existing.get("signature") == sig for existing in self.pending_transactions):
            raise ValueError("Duplicate transaction signature in mempool")

        tx_copy = dict(tx)
        tx_copy["fee"] = fee
        tx_copy.setdefault("currency", TICKER)
        tx_copy.setdefault("timestamp", time.time())
        self.pending_transactions.append(tx_copy)

    def _prioritized_pending_transactions(self) -> list[dict[str, Any]]:
        """Sort pending transactions by highest fee first, then earliest timestamp."""
        return sorted(
            self.pending_transactions,
            key=lambda tx: (-self._tx_fee(tx), float(tx.get("timestamp", 0.0))),
        )

    def build_candidate_block(self, miner_address: str) -> tuple[Block, list[str]]:
        if not miner_address:
            raise ValueError("miner_address is required")

        self.prune_expired_pending()
        ordered_pending = self._prioritized_pending_transactions()

        selected_txs: list[dict[str, Any]] = []
        selected_sigs: list[str] = []
        running_spend: dict[str, int] = {}
        total_fees = 0

        for tx in ordered_pending:
            sender = tx["sender"]
            amount = self._tx_amount(tx)
            fee = self._tx_fee(tx)
            needed = amount + fee
            confirmed_sender_bal = self.get_confirmed_balance(sender)
            already_spent_in_block = running_spend.get(sender, 0)
            if confirmed_sender_bal - already_spent_in_block < needed:
                continue

            running_spend[sender] = already_spent_in_block + needed
            selected_txs.append(dict(tx))
            if tx.get("signature"):
                selected_sigs.append(tx["signature"])
            total_fees += fee

        next_index = len(self.chain)
        reward = self.get_mining_reward(next_index) + total_fees
        coinbase_tx: dict[str, Any] = {
            "sender": "COINBASE",
            "recipient": miner_address,
            "amount": reward,
            "fee": 0,
            "currency": TICKER,
            "tx_nonce": next_index,
            "timestamp": time.time(),
        }

        next_difficulty = self.get_next_difficulty()
        self.difficulty = next_difficulty

        prev_block = self.chain[-1]
        candidate = Block(
            index=next_index,
            timestamp=time.time(),
            transactions=[coinbase_tx, *selected_txs],
            previous_hash=prev_block.hash,
            nonce=0,
            difficulty=next_difficulty,
        )
        return candidate, selected_sigs

    @staticmethod
    def proof_of_work(block: Block) -> str:
        target = "0" * max(0, block.difficulty)
        nonce = 0
        while True:
            block.nonce = nonce
            digest = block.compute_hash()
            if digest.startswith(target):
                return digest
            nonce += 1

    def commit_mined_block(self, block: Block, included_sigs: list[str] | None = None) -> bool:
        if len(self.chain) == 0:
            return False
        prev_block = self.chain[-1]
        if block.index != prev_block.index + 1:
            return False
        if block.previous_hash != prev_block.hash:
            return False
        if not isinstance(block.difficulty, int) or isinstance(block.difficulty, bool) or block.difficulty < 1:
            return False
        target = "0" * block.difficulty
        computed = block.compute_hash()
        if block.hash != computed or not computed.startswith(target):
            return False

        self.chain.append(block)
        self.difficulty = block.difficulty
        included_set = set(included_sigs or [])
        confirmed_tx_sigs = {
            tx.get("signature") for tx in block.transactions if tx.get("signature")
        }
        remove_sigs = included_set | confirmed_tx_sigs
        self.pending_transactions = [
            tx for tx in self.pending_transactions if tx.get("signature") not in remove_sigs
        ]
        return True

    def mine_pending_transactions(self, miner_address: str) -> Block:
        candidate, included_sigs = self.build_candidate_block(miner_address)
        candidate.hash = self.proof_of_work(candidate)
        committed = self.commit_mined_block(candidate, included_sigs)
        if not committed:
            raise RuntimeError("Failed to commit mined block")
        return candidate

    def is_chain_valid(self) -> bool:
        if not self.chain:
            return False

        genesis = self.chain[0]
        expected_genesis = self._create_genesis_block()
        if genesis.index != 0 or genesis.previous_hash != expected_genesis.previous_hash:
            return False
        if genesis.hash != genesis.compute_hash():
            return False

        seen_nonces: dict[str, set[int]] = {}
        running_balances: dict[str, int] = {}

        for i in range(1, len(self.chain)):
            curr = self.chain[i]
            prev = self.chain[i - 1]

            if curr.index != prev.index + 1:
                return False
            if curr.previous_hash != prev.hash:
                return False
            if not isinstance(curr.difficulty, int) or isinstance(curr.difficulty, bool) or curr.difficulty < 1:
                return False
            target = "0" * curr.difficulty
            if curr.hash != curr.compute_hash() or not curr.hash.startswith(target):
                return False

            coinbase_count = 0
            expected_fees_in_block = 0
            coinbase_payouts: list[tuple[str, int]] = []

            for tx in curr.transactions:
                sender = tx.get("sender")
                recipient = tx.get("recipient")
                if not recipient:
                    return False

                if sender == "COINBASE":
                    coinbase_count += 1
                    if coinbase_count > 1:
                        return False
                    amt = tx.get("amount")
                    if not isinstance(amt, int) or isinstance(amt, bool) or amt < 0:
                        return False
                    coinbase_payouts.append((recipient, amt))
                    continue

                if not sender or not verify_transaction_signature(tx):
                    return False

                try:
                    amt = self._tx_amount(tx)
                    fee = self._tx_fee(tx)
                except ValueError:
                    return False

                nonce = tx.get("tx_nonce")
                if not isinstance(nonce, int) or isinstance(nonce, bool) or nonce <= 0:
                    return False

                sender_nonces = seen_nonces.setdefault(sender, set())
                if nonce in sender_nonces:
                    return False
                sender_nonces.add(nonce)

                sender_bal = running_balances.get(sender, 0)
                if sender_bal < amt + fee:
                    return False
                running_balances[sender] = sender_bal - (amt + fee)
                running_balances[recipient] = running_balances.get(recipient, 0) + amt
                expected_fees_in_block += fee

            max_allowed_coinbase = self.get_mining_reward(curr.index) + expected_fees_in_block
            for miner_addr, payout in coinbase_payouts:
                if payout > max_allowed_coinbase:
                    return False
                running_balances[miner_addr] = running_balances.get(miner_addr, 0) + payout

        return True

    def to_dict(self) -> dict[str, Any]:
        return {
            "coin_name": COIN_NAME,
            "ticker": TICKER,
            "chain_id": self.chain_id,
            "difficulty": self.difficulty,
            "initial_reward": self.initial_reward,
            "halving_interval": self.halving_interval,
            "pending_ttl_seconds": self.pending_ttl_seconds,
            "target_block_time": self.target_block_time,
            "adjustment_interval": self.adjustment_interval,
            "chain": [blk.to_dict() for blk in self.chain],
            "pending_transactions": list(self.pending_transactions),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BengalCoinChain:
        chain_obj = cls(
            difficulty=int(data.get("difficulty", 2)),
            initial_reward=int(data.get("initial_reward", 50)),
            halving_interval=int(data.get("halving_interval", 10)),
            pending_ttl_seconds=float(data.get("pending_ttl_seconds", 300.0)),
            chain_id=str(data.get("chain_id", DEFAULT_CHAIN_ID)),
            target_block_time=float(data.get("target_block_time", 10.0)),
            adjustment_interval=int(data.get("adjustment_interval", 5)),
        )
        blocks = [Block.from_dict(b) for b in data.get("chain", [])]
        if blocks:
            chain_obj.chain = blocks
        chain_obj.pending_transactions = list(data.get("pending_transactions", []))
        return chain_obj

    def save_to_json(self, path: str | Path) -> None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target.with_suffix(f"{target.suffix}.tmp")
        serialized = json.dumps(self.to_dict(), indent=2)
        tmp_path.write_text(serialized, encoding="utf-8")
        tmp_path.replace(target)

    @classmethod
    def load_from_json(cls, path: str | Path) -> BengalCoinChain:
        raw = Path(path).read_text(encoding="utf-8")
        data = json.loads(raw)
        loaded = cls.from_dict(data)
        if not loaded.is_chain_valid():
            raise ValueError(f"Persisted chain in {path} failed validation")
        return loaded
