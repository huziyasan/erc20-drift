# erc20-drift

**Your transfer ledger says 1,150. The token contract says 1,162. Where did 12 units come from?**

| Ledger item | Raw units |
|---|---:|
| Balance after block 100 | 1,000 |
| Received in blocks 101–120 | +250 |
| Sent in blocks 101–120 | −100 |
| Expected after block 120 | 1,150 |
| Observed after block 120 | 1,162 |
| **Unexplained** | **+12** |

`erc20-drift` calculates that difference exactly, finds the first interval where it appears, and lists
what evidence would explain it. It never invents a transfer to make the numbers match. It works
offline and has no dependencies.

## Install

```bash
pip install erc20-drift
```

## Use in Python

```python
from erc20_drift import BlockRange, Checkpoint, Coverage, Transfer, localize

transfers = [Transfer.from_log(log, chain_id=1) for log in logs]
report = localize(checkpoints, transfers, coverage)

print(report.overall.residual_raw, report.overall.status)
print(report.earliest_discrepancy)
```

- `Checkpoint` is a balance read after a block, with that block's hash. Use `None` when it is
  unavailable.
- `Coverage` says which block ranges your transfer export completely covers, and gives the hash of
  each block that holds a transfer or checkpoint.
- `reconcile(opening, closing, transfers, coverage)` checks a single interval.

`examples/demo.py` compares a conventional token with a rebasing one.

## Use from the command line

```bash
erc20-drift reconcile --scope scope.json --transfers transfers.jsonl --out report.json
```

```json
{
  "schema_version": 1,
  "chain_id": 1,
  "token": "0x...",
  "holder": "0x...",
  "checkpoints": [
    {"block_number": 100, "block_hash": "0x...", "balance_raw": "1000"},
    {"block_number": 120, "block_hash": "0x...", "balance_raw": "1162"}
  ],
  "coverage": {
    "ranges": [{"first": 101, "last": 120}],
    "block_hashes": {"100": "0x...", "105": "0x...", "120": "0x..."}
  }
}
```

`transfers.jsonl` holds one JSON-RPC log on each line, or rows with `block_number`, `block_hash`,
`transaction_hash`, `log_index`, `sender`, `recipient` and `amount_raw`.

## Statuses

| Status | Meaning | Exit code |
|---|---|---:|
| `RECONCILED` | The transfers explain the balance change exactly | 0 |
| `UNEXPLAINED` | The data is complete and a difference remains | 1 |
| `INVALID` | Rows contradict each other or come from two branches | 2 |
| `INCOMPLETE` | Blocks or hashes are missing, even if the residual is zero | 3 |
| `UNKNOWN` | A balance is unavailable, so there is no residual | 3 |

Malformed input also exits with 2. If intervals differ, `INVALID` comes first, then `UNEXPLAINED`.

## Details that matter

- An interval covers the blocks after the opening checkpoint, up to and including the closing one.
- Amounts are integers. Reports write them as decimal strings, because JavaScript and many JSON tools
  round large numbers. Floats are rejected.
- Repeated rows are counted as supplied and reported, together with the residual without them.
- Every interval between checkpoints is computed. Errors of +12 and −12 cancel overall but both appear.
- ERC-721 transfers share the ERC-20 event signature. They are rejected, not misread.

## Limits

- A residual is a measurement, not a diagnosis. Rebases, fees, missing rows and bad checkpoints can look
  the same.
- One token and one holder per run. Rebasing models such as share accounting are not built in.
- Coverage is what you declare. The package cannot tell whether an export silently lost a row.

Requires Python 3.10+. MIT license.
