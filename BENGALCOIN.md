# BengalCoin: A Peer-to-Peer Proof-of-Work Account Ledger

## Abstract
BengalCoin (`BGC`) is a peer-to-peer Proof-of-Work account ledger designed around Ed25519 digital signatures, deterministic `bgc1...` account addresses, per-transaction nonces (`tx_nonce`) for replay protection, periodic difficulty adjustment, and halving block rewards. Nodes maintain a deterministic account state from confirmed blocks and pending transactions, persist chain state atomically to JSON, and validate chain integrity upon loading.

## 1. Introduction
A reliable peer-to-peer ledger requires clear, verifiable rules for ownership, authorization, balance accounting, block production, and state recovery. Rather than relying on a central custodian or ephemeral in-memory state, BengalCoin defines explicit rules for signing transactions, rejecting duplicate nonces or invalid signatures, computing balances and mining rewards, and saving validated chain state to disk.

In the reference implementation, `Wallet` handles Ed25519 key generation and transaction signing, `BengalCoinChain` governs ledger state, Proof-of-Work mining, difficulty adjustment, and JSON persistence, and `cli.py` exposes command-line operations for wallet creation, transaction submission, mining, inspection, and node startup.

## 2. Addresses, Keys, and Signatures
Each BengalCoin account is backed by an Ed25519 keypair consisting of a private signing key and a public verifying key. A wallet address is derived deterministically from the raw bytes of the Ed25519 public key by computing its SHA-256 hexadecimal digest and prefixing `"bgc1"` to the first 32 hexadecimal characters:

`address = "bgc1" + sha256_hex(raw_pub_key)[:32]`

Before signing or verifying a standard transaction, the protocol constructs a canonical JSON object with sorted keys and compact separators (`sort_keys=True`, `separators=(",", ":")`, UTF-8) over `sender`, `recipient`, `amount`, `fee` (default `0`), `currency` (default `"BGC"`), `tx_nonce`, and `timestamp`. When validating a non-coinbase transaction, a node verifies that `address_from_public_key_hex(public_key)` matches `sender` and that the Ed25519 signature is valid over this canonical payload. Transactions marked with `sender == "COINBASE"` bypass standard signature checks during chain replay, while manual submission of `COINBASE` transactions through `add_transaction` is rejected.

## 3. Account Balances and Nonce Replay Protection
BengalCoin tracks account balances by replaying transactions across blocks starting from index `0`. For each block, a `COINBASE` payout credits `amount` to `recipient`, whereas a standard transfer debits `amount + fee` from `sender` and credits `amount` to `recipient`. Amounts and fees must be integers (and not booleans), with `amount > 0` and `fee >= 0`.

Before calculating available spending power, the ledger prunes expired pending transactions whose age exceeds `pending_ttl_seconds` (default `300.0` seconds). An address's available balance is its confirmed balance minus the sum of `amount + fee` across its currently active pending transactions:

`available_balance(A) = confirmed_balance(A) - sum(amount_t + fee_t for t in active_pending(A))`

To prevent replay attacks and duplicate submissions, every standard transaction must supply a positive integer `tx_nonce > 0` that has not already appeared in confirmed blocks or pending transactions for that `sender`, and its signature must not already exist in the pending pool.

## 4. Genesis Block, Mining, and Issuance
The chain begins with a deterministic genesis block at index `0`, using `timestamp = 1700000000.0`, an empty transaction list `[]`, `previous_hash = "0" * 64`, `nonce = 0`, and `difficulty = 2`. Every block computes its hash as the SHA-256 hexadecimal digest of compact sorted JSON over `index`, `timestamp`, `transactions`, `previous_hash`, `nonce`, and `difficulty`.

When constructing a candidate block for a target `miner_address`, pending transactions are ordered by highest `fee` first and earliest `timestamp` second, and included when the sender's confirmed balance in the block covers `amount + fee`. The block includes a single `COINBASE` transaction at the front paying the base block reward plus all included transaction fees to `miner_address`, with `tx_nonce` equal to `next_index` and `fee = 0`.

With defaults `initial_reward = 50` and `halving_interval = 10`, the base block reward at `block_height` halves every `halving_interval` blocks:

- If `halving_interval <= 0`: `reward = initial_reward`
- If `halving_interval > 0`: `halvings = max(0, block_height // halving_interval)` and `reward = initial_reward >> min(halvings, 62)`

Proof-of-Work searches integer values of `nonce` starting from `0` until the block hash begins with `"0" * difficulty` (default `difficulty = 2`).

## 5. Difficulty Adjustment, Chain Work, and Persistence
Difficulty adjusts dynamically using `target_block_time` (default `10.0` seconds) and `adjustment_interval` (default `5` blocks). Adjustment is evaluated only when `adjustment_interval > 0`, `len(chain) > adjustment_interval`, and `(len(chain) - 1) % adjustment_interval == 0`. Over the interval from `recent_start = chain[-1 - adjustment_interval]` to `latest = chain[-1]`:

- `elapsed = max(0.001, latest.timestamp - recent_start.timestamp)`
- `expected = max(0.001, target_block_time * adjustment_interval)`

The next difficulty is then computed as:

- If `elapsed < 0.5 * expected`: `next_difficulty = current_difficulty + 1`
- Else if `elapsed > 2.0 * expected`: `next_difficulty = max(1, current_difficulty - 1)`
- Else: `next_difficulty = current_difficulty`

Cumulative Proof-of-Work across a sequence of blocks is defined as:

`chain_work = sum(16 ** max(0, block.difficulty) for block in blocks)`

Chain state can be written atomically to JSON via a temporary file replacement (`save_to_json`) and reloaded with full structural and ledger validation (`load_from_json` via `is_chain_valid()`). In `cli.py`, `node` currently defaults to `--host 127.0.0.1` and `--port 8001` without `--persist` or `--sync-interval` enabled by default, and `cmd_node` does not yet pass a `--chain-id` option (leaving `DEFAULT_CHAIN_ID = "bengalcoin-devnet-1"`). As with any cryptocurrency protocol, publishing a specification and running nodes establishes open rules and state transitions, whereas market valuation depends on real user demand, liquidity, and independent participation.