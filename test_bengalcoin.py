import json
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any

from bengalcoin import BengalCoinChain, Wallet
from node import BengalCoinNode, start_background_server, wait_for_node

PROJECT_ROOT = Path(__file__).resolve().parent
CLI_PATH = PROJECT_ROOT / "cli.py"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class TestBengalCoinChain(unittest.TestCase):
    def setUp(self) -> None:
        self.miner = Wallet()
        self.alice = Wallet()
        self.bob = Wallet()

    def test_confirmed_and_available_balances_and_overspend_guard(self) -> None:
        chain = BengalCoinChain(difficulty=1)
        chain.mine_pending_transactions(self.miner.address)
        fund_tx = self.miner.sign_transaction(
            recipient=self.alice.address,
            amount=20,
            fee=1,
            tx_nonce=1,
        )
        chain.add_transaction(fund_tx)
        self.assertEqual(chain.get_confirmed_balance(self.alice.address), 0)
        self.assertEqual(chain.get_available_balance(self.alice.address), 0)

        chain.mine_pending_transactions(self.miner.address)
        self.assertEqual(chain.get_confirmed_balance(self.alice.address), 20)
        self.assertEqual(chain.get_available_balance(self.alice.address), 20)

        overspend_tx = self.alice.sign_transaction(
            recipient=self.bob.address,
            amount=25,
            fee=1,
            tx_nonce=1,
        )
        with self.assertRaises(ValueError):
            chain.add_transaction(overspend_tx)

    def test_ed25519_signing_and_tamper_detection(self) -> None:
        chain = BengalCoinChain(difficulty=1)
        chain.mine_pending_transactions(self.alice.address)
        tx = self.alice.sign_transaction(
            recipient=self.bob.address,
            amount=5,
            fee=1,
            tx_nonce=1,
        )
        chain.add_transaction(tx)

        tampered = dict(tx)
        tampered["amount"] = int(tampered["amount"]) + 10
        with self.assertRaises(ValueError):
            chain.add_transaction(tampered)

    def test_nonce_replay_protection_pending_and_confirmed(self) -> None:
        chain = BengalCoinChain(difficulty=1)
        chain.mine_pending_transactions(self.alice.address)

        tx1 = self.alice.sign_transaction(
            recipient=self.bob.address,
            amount=4,
            fee=1,
            tx_nonce=1,
        )
        chain.add_transaction(tx1)
        with self.assertRaises(ValueError):
            chain.add_transaction(tx1)

        chain.mine_pending_transactions(self.miner.address)
        with self.assertRaises(ValueError):
            chain.add_transaction(tx1)

    def test_pending_ttl_expiration(self) -> None:
        chain = BengalCoinChain(difficulty=1, pending_ttl_seconds=10.0)
        chain.mine_pending_transactions(self.alice.address)
        tx = self.alice.sign_transaction(
            recipient=self.bob.address,
            amount=3,
            fee=1,
            tx_nonce=1,
            timestamp=1_700_000_000.0,
        )
        chain.add_transaction(tx)
        chain.prune_expired_pending(now=1_700_000_020.0)
        self.assertEqual(len(chain.pending_transactions), 0)

    def test_transaction_fees_prioritization_and_miner_reward(self) -> None:
        chain = BengalCoinChain(difficulty=1, initial_reward=50)
        chain.mine_pending_transactions(self.alice.address)

        low_fee_tx = self.alice.sign_transaction(
            recipient=self.bob.address,
            amount=2,
            fee=1,
            tx_nonce=1,
            timestamp=1_700_000_010.0,
        )
        high_fee_tx = self.alice.sign_transaction(
            recipient=self.bob.address,
            amount=2,
            fee=5,
            tx_nonce=2,
            timestamp=1_700_000_020.0,
        )
        chain.add_transaction(low_fee_tx)
        chain.add_transaction(high_fee_tx)

        before_miner_bal = chain.get_confirmed_balance(self.miner.address)
        blk = chain.mine_pending_transactions(self.miner.address)
        self.assertIsNotNone(blk)

        included_non_coinbase = [
            tx for tx in blk.transactions if tx.get("sender") != "COINBASE"
        ]
        if len(included_non_coinbase) >= 2:
            self.assertGreaterEqual(
                included_non_coinbase[0].get("fee", 0),
                included_non_coinbase[1].get("fee", 0),
            )
        included_fees = sum(int(tx.get("fee", 0)) for tx in included_non_coinbase)
        self.assertEqual(
            chain.get_confirmed_balance(self.miner.address),
            before_miner_bal + 50 + included_fees,
        )

    def test_dynamic_difficulty_increases_on_fast_blocks(self) -> None:
        chain = BengalCoinChain(
            difficulty=1,
            target_block_time=10.0,
            adjustment_interval=4,
        )
        base_ts = chain.chain[0].timestamp
        for i in range(1, 5):
            blk = chain.mine_pending_transactions(self.miner.address)
            blk.timestamp = base_ts + i * 1.0
            blk.hash = chain.proof_of_work(blk)

        self.assertGreater(chain.get_next_difficulty(), 1)
        self.assertTrue(chain.is_chain_valid())

    def test_dynamic_difficulty_decreases_on_slow_blocks(self) -> None:
        chain = BengalCoinChain(
            difficulty=3,
            target_block_time=10.0,
            adjustment_interval=4,
        )
        base_ts = chain.chain[0].timestamp
        for i in range(1, 5):
            blk = chain.mine_pending_transactions(self.miner.address)
            blk.timestamp = base_ts + i * 60.0
            blk.hash = chain.proof_of_work(blk)

        self.assertLess(chain.get_next_difficulty(), 3)
        self.assertTrue(chain.is_chain_valid())

    def test_dynamic_difficulty_unchanged_within_target_window(self) -> None:
        chain = BengalCoinChain(
            difficulty=2,
            target_block_time=10.0,
            adjustment_interval=4,
        )
        base_ts = chain.chain[0].timestamp
        for i in range(1, 5):
            blk = chain.mine_pending_transactions(self.miner.address)
            blk.timestamp = base_ts + i * 10.0
            blk.hash = chain.proof_of_work(blk)

        self.assertEqual(chain.get_next_difficulty(), 2)
        self.assertTrue(chain.is_chain_valid())

    def test_dynamic_difficulty_clamps_to_minimum_of_one_on_slow_blocks(self) -> None:
        chain = BengalCoinChain(
            difficulty=1,
            target_block_time=10.0,
            adjustment_interval=4,
        )
        base_ts = chain.chain[0].timestamp
        for i in range(1, 5):
            blk = chain.mine_pending_transactions(self.miner.address)
            blk.timestamp = base_ts + i * 60.0
            blk.hash = chain.proof_of_work(blk)

        self.assertEqual(chain.get_next_difficulty(), 1)
        next_blk = chain.mine_pending_transactions(self.miner.address)
        self.assertEqual(next_blk.difficulty, 1)
        self.assertEqual(chain.difficulty, 1)
        self.assertTrue(chain.is_chain_valid())

    def test_dynamic_difficulty_steps_down_to_one_and_stays_clamped(self) -> None:
        chain = BengalCoinChain(
            difficulty=2,
            target_block_time=10.0,
            adjustment_interval=4,
        )
        base_ts = chain.chain[0].timestamp
        for i in range(1, 5):
            blk = chain.mine_pending_transactions(self.miner.address)
            blk.timestamp = base_ts + i * 60.0
            blk.hash = chain.proof_of_work(blk)

        self.assertEqual(chain.get_next_difficulty(), 1)
        blk_5 = chain.mine_pending_transactions(self.miner.address)
        blk_5.timestamp = base_ts + 5 * 60.0
        blk_5.hash = chain.proof_of_work(blk_5)
        self.assertEqual(blk_5.difficulty, 1)

        for i in range(6, 9):
            blk = chain.mine_pending_transactions(self.miner.address)
            blk.timestamp = base_ts + i * 60.0
            blk.hash = chain.proof_of_work(blk)

        self.assertEqual(chain.get_next_difficulty(), 1)
        next_blk = chain.mine_pending_transactions(self.miner.address)
        self.assertEqual(next_blk.difficulty, 1)
        self.assertEqual(chain.difficulty, 1)
        self.assertTrue(chain.is_chain_valid())

    def test_invalid_previous_hash_fails_chain_validation(self) -> None:
        chain = BengalCoinChain(difficulty=1)
        blk1 = chain.mine_pending_transactions(self.miner.address)
        blk2 = chain.mine_pending_transactions(self.miner.address)
        self.assertTrue(chain.is_chain_valid())

        blk2.previous_hash = "00" * 32
        self.assertFalse(chain.is_chain_valid())
        self.assertIsNotNone(blk1)

    def test_halving_boundary_reduces_coinbase_reward(self) -> None:
        chain = BengalCoinChain(difficulty=1, initial_reward=50, halving_interval=2)

        blk1 = chain.mine_pending_transactions(self.miner.address)
        blk2 = chain.mine_pending_transactions(self.miner.address)
        blk3 = chain.mine_pending_transactions(self.miner.address)
        blk4 = chain.mine_pending_transactions(self.miner.address)

        cb1 = next(tx for tx in blk1.transactions if tx.get("sender") == "COINBASE")
        cb2 = next(tx for tx in blk2.transactions if tx.get("sender") == "COINBASE")
        cb3 = next(tx for tx in blk3.transactions if tx.get("sender") == "COINBASE")
        cb4 = next(tx for tx in blk4.transactions if tx.get("sender") == "COINBASE")

        self.assertEqual(cb1["amount"], 50)
        self.assertEqual(cb2["amount"], 25)
        self.assertEqual(cb3["amount"], 25)
        self.assertEqual(cb4["amount"], 12)
        self.assertTrue(chain.is_chain_valid())

    def test_duplicate_nonce_across_blocks_fails_chain_validation(self) -> None:
        chain = BengalCoinChain(difficulty=1, initial_reward=50)
        chain.mine_pending_transactions(self.alice.address)

        tx1 = self.alice.sign_transaction(
            recipient=self.bob.address,
            amount=5,
            fee=1,
            tx_nonce=1,
        )
        chain.add_transaction(tx1)
        chain.mine_pending_transactions(self.miner.address)
        self.assertTrue(chain.is_chain_valid())

        reused_nonce_tx = self.alice.sign_transaction(
            recipient=self.bob.address,
            amount=3,
            fee=1,
            tx_nonce=1,
        )
        blk2 = chain.mine_pending_transactions(self.miner.address)
        blk2.transactions.append(reused_nonce_tx)
        blk2.nonce = 0
        blk2.hash = chain.proof_of_work(blk2)

        self.assertFalse(chain.is_chain_valid())

    def test_excessive_coinbase_reward_fails_chain_validation(self) -> None:
        chain = BengalCoinChain(difficulty=1, initial_reward=50, halving_interval=10)
        blk1 = chain.mine_pending_transactions(self.miner.address)
        self.assertTrue(chain.is_chain_valid())

        for tx in blk1.transactions:
            if tx.get("sender") == "COINBASE":
                tx["amount"] = 51
        blk1.nonce = 0
        blk1.hash = chain.proof_of_work(blk1)

        self.assertFalse(chain.is_chain_valid())

    def test_json_save_and_load(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "chain_state.json"
            chain = BengalCoinChain(difficulty=1)
            chain.mine_pending_transactions(self.miner.address)
            chain.save_to_json(path)

            loaded = BengalCoinChain.load_from_json(path)
            self.assertEqual(len(loaded.chain), len(chain.chain))
            self.assertTrue(loaded.is_chain_valid())


class TestTwoNodeSync(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp_dir.name)
        self.miner = Wallet()
        self.alice = Wallet()
        self.bob = Wallet()

        self.port_a = _free_port()
        self.port_b = _free_port()
        self.url_a = f"http://127.0.0.1:{self.port_a}"
        self.url_b = f"http://127.0.0.1:{self.port_b}"

        self.persist_a = self.root / "node_a.json"
        self.persist_b = self.root / "node_b.json"

        self.chain_a = BengalCoinChain(difficulty=1, initial_reward=50, halving_interval=10)
        self.chain_b = BengalCoinChain(difficulty=1, initial_reward=50, halving_interval=10)

        self.node_a = BengalCoinNode(
            chain=self.chain_a,
            peers=[self.url_b],
            persistence_path=self.persist_a,
        )
        self.node_b = BengalCoinNode(
            chain=self.chain_b,
            peers=[self.url_a],
            persistence_path=self.persist_b,
        )

        self.server_a = start_background_server(self.node_a, host="127.0.0.1", port=self.port_a)
        self.server_b = start_background_server(self.node_b, host="127.0.0.1", port=self.port_b)
        self.assertTrue(wait_for_node(self.url_a))
        self.assertTrue(wait_for_node(self.url_b))

    def tearDown(self) -> None:
        self.node_a.close()
        self.node_b.close()
        self.server_a.shutdown()
        self.server_a.server_close()
        self.server_b.shutdown()
        self.server_b.server_close()
        self.tmp_dir.cleanup()

    def _run_cli(self, *args: str) -> dict[str, Any]:
        proc = subprocess.run(
            [sys.executable, str(CLI_PATH), *args],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"CLI failed ({args}): {proc.stderr}")
        return json.loads(proc.stdout)

    def test_tx_propagation_mining_and_longest_chain_sync(self) -> None:
        self.node_a.mine_and_broadcast(self.alice.address, propagate=True)
        tx = self.alice.sign_transaction(
            recipient=self.bob.address,
            amount=10,
            fee=1,
            tx_nonce=1,
        )
        self.node_a.accept_local_transaction(tx, propagate=True)
        self.assertEqual(len(self.node_b.chain.pending_transactions), 1)

        self.node_a.mine_and_broadcast(self.miner.address, propagate=True)
        self.assertEqual(len(self.node_b.chain.chain), len(self.node_a.chain.chain))
        self.assertEqual(self.node_b.chain.get_confirmed_balance(self.bob.address), 10)

    def test_adopts_higher_work_chain_and_rejects_lower_work_chain(self) -> None:
        self.node_a.mine_and_broadcast(self.miner.address, propagate=False)
        self.node_a.mine_and_broadcast(self.miner.address, propagate=False)
        self.node_b.mine_and_broadcast(self.miner.address, propagate=False)

        sync_a = self.node_a.sync_with_peers()
        self.assertEqual(sync_a["adopted_from"], [])
        self.assertEqual(len(self.node_a.chain.chain), 3)

        sync_b = self.node_b.sync_with_peers()
        self.assertEqual(sync_b["adopted_from"], [self.url_a])
        self.assertEqual(len(self.node_b.chain.chain), 3)

    def test_rejects_shorter_and_invalid_chains_on_sync(self) -> None:
        self.node_a.mine_and_broadcast(self.miner.address, propagate=False)
        self.node_a.mine_and_broadcast(self.miner.address, propagate=False)

        bad_chain = BengalCoinChain(difficulty=1)
        bad_chain.mine_pending_transactions(self.miner.address)
        bad_chain.mine_pending_transactions(self.miner.address)
        bad_chain.chain[-1].hash = "deadbeef" * 8

        self.assertFalse(self.node_a.try_replace_chain(bad_chain.to_dict()))
        self.assertTrue(self.node_a.chain.is_chain_valid())

    def test_rejects_mismatched_chain_id_and_equal_work_chain(self) -> None:
        self.node_a.mine_and_broadcast(self.miner.address, propagate=False)

        wrong_chain_id = BengalCoinChain(
            difficulty=1,
            initial_reward=50,
            halving_interval=10,
            chain_id="bengalcoin-other-net",
        )
        wrong_chain_id.mine_pending_transactions(self.miner.address)
        wrong_chain_id.mine_pending_transactions(self.miner.address)
        self.assertFalse(self.node_a.try_replace_chain(wrong_chain_id.to_dict()))

        equal_work_chain = BengalCoinChain(difficulty=1, initial_reward=50, halving_interval=10)
        equal_work_chain.mine_pending_transactions(self.miner.address)
        self.assertEqual(equal_work_chain.get_work(), self.node_a.chain.get_work())
        self.assertFalse(self.node_a.try_replace_chain(equal_work_chain.to_dict()))

    def test_unreachable_peer_sync_and_broadcast_do_not_crash(self) -> None:
        dead_port = _free_port()
        dead_url = f"http://127.0.0.1:{dead_port}"

        isolated_chain = BengalCoinChain(difficulty=1, initial_reward=50, halving_interval=10)
        isolated_chain.mine_pending_transactions(self.miner.address)
        isolated_node = BengalCoinNode(
            chain=isolated_chain,
            peers=[dead_url],
            persistence_path=self.root / "isolated.json",
        )
        try:
            sync_result = isolated_node.sync_with_peers()
            self.assertEqual(sync_result["status"], "synced")
            self.assertEqual(sync_result["adopted_from"], [])
            self.assertEqual(sync_result["chain_length"], len(isolated_chain.chain))

            tx = self.miner.sign_transaction(
                recipient=self.alice.address,
                amount=5,
                fee=1,
                tx_nonce=1,
            )
            isolated_node.accept_local_transaction(tx, propagate=True)
            isolated_node.broadcast_chain()
            self.assertTrue(isolated_node.chain.is_chain_valid())
        finally:
            isolated_node.close()

    def test_periodic_background_sync_adopts_longer_chain(self) -> None:
        self.node_a.mine_and_broadcast(self.miner.address, propagate=False)
        self.node_a.mine_and_broadcast(self.miner.address, propagate=False)

        bg_node = BengalCoinNode(
            chain=BengalCoinChain(difficulty=1, initial_reward=50, halving_interval=10),
            peers=[self.url_a],
            sync_interval_seconds=0.1,
        )
        try:
            deadline = time.monotonic() + 2.0
            while (
                time.monotonic() < deadline
                and len(bg_node.chain.chain) < len(self.node_a.chain.chain)
            ):
                time.sleep(0.05)
            self.assertEqual(len(bg_node.chain.chain), len(self.node_a.chain.chain))
        finally:
            bg_node.close()

    def test_node_autosave_on_mine_and_adopt_and_reload_on_startup(self) -> None:
        self.node_a.mine_and_broadcast(self.miner.address, propagate=False)
        self.node_b.sync_with_peers()

        self.assertTrue(self.persist_a.exists())
        self.assertTrue(self.persist_b.exists())

        reloaded_b = BengalCoinNode(
            chain=BengalCoinChain(difficulty=1),
            persistence_path=self.persist_b,
        )
        try:
            self.assertEqual(len(reloaded_b.chain.chain), len(self.node_b.chain.chain))
            self.assertEqual(
                reloaded_b.chain.get_confirmed_balance(self.miner.address),
                self.node_b.chain.get_confirmed_balance(self.miner.address),
            )
        finally:
            reloaded_b.close()

    def test_cli_subcommands_end_to_end(self) -> None:
        wallet_a = self.root / "alice.json"
        wallet_b = self.root / "bob.json"
        wallet_a.write_text(
            json.dumps(
                {
                    "address": self.alice.address,
                    "public_key": self.alice.public_key,
                    "private_key": self.alice.private_key,
                }
            ),
            encoding="utf-8",
        )
        wallet_b.write_text(
            json.dumps(
                {
                    "address": self.bob.address,
                    "public_key": self.bob.public_key,
                    "private_key": self.bob.private_key,
                }
            ),
            encoding="utf-8",
        )

        self._run_cli("mine", "--node", self.url_a, "--address", self.alice.address)
        self._run_cli(
            "send",
            "--node",
            self.url_a,
            "--from",
            str(wallet_a),
            "--to",
            self.bob.address,
            "--amount",
            "15",
            "--fee",
            "1",
            "--nonce",
            "1",
        )

        mempool_before_mine = self._run_cli("mempool", "--node", self.url_a)
        self.assertEqual(mempool_before_mine["count"], 1)

        acct_pending = self._run_cli("account", "--node", self.url_a, "--address", self.alice.address)
        self.assertEqual(acct_pending["confirmed_BGC"], 50)
        self.assertEqual(acct_pending["available_BGC"], 34)
        self.assertEqual(acct_pending["pending_nonces"], [1])
        self.assertEqual(acct_pending["next_nonce"], 2)

        self._run_cli("mine", "--node", self.url_a, "--address", self.miner.address)
        self._run_cli("sync", "--node", self.url_b)

        mempool_after_mine = self._run_cli("mempool", "--node", self.url_a)
        self.assertEqual(mempool_after_mine["count"], 0)

        acct_confirmed = self._run_cli(
            "account", "--node", self.url_b, "--address", self.alice.address
        )
        self.assertEqual(acct_confirmed["confirmed_nonces"], [1])
        self.assertEqual(acct_confirmed["pending_nonces"], [])
        self.assertEqual(acct_confirmed["next_nonce"], 2)
        self.assertGreaterEqual(acct_confirmed["transaction_count"], 2)

        bal = self._run_cli("balance", "--node", self.url_b, "--address", self.bob.address)
        self.assertEqual(bal["confirmed_BGC"], 15)

        status = self._run_cli("status", "--node", self.url_b)
        self.assertEqual(status["chain_length"], 3)

        info = self._run_cli("info", "--node", self.url_b)
        self.assertEqual(info["ticker"], "BGC")

        blk1 = self._run_cli("block", "--node", self.url_b, "--index", "1")
        self.assertEqual(blk1["index"], 1)


if __name__ == "__main__":
    unittest.main()
