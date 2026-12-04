# BengalCoin (`BGC`)

BengalCoin (`BGC`) is a proof-of-work blockchain protocol with an Ed25519-signed account-based ledger, dynamic difficulty adjustment, halving rewards, and JSON persistence.

- **White Paper:** [`BENGALCOIN.md`](BENGALCOIN.md)
- **Default Chain ID:** `bengalcoin-devnet-1`

## Repository Contents

- `BENGALCOIN.md` — Protocol specification and white paper
- `bengalcoin.py` — Core blockchain, wallet/signing, transaction validation, and mining logic
- `node.py` & `run_node.py` — HTTP node server and peer synchronization support
- `cli.py` — Command-line interface for running nodes, wallets, mining, transfers, and queries
- `test_bengalcoin.py` — Protocol and node test suite

Local wallet keys (`keys/`), chain persistence files (`data/`), and backups are kept out of version control via `.gitignore`.

## Quick Start

### 1. Run Tests

```bash
python test_bengalcoin.py
