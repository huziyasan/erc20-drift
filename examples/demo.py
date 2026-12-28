"""Compare a conventional token with a rebasing one. Run: python examples/demo.py

The rebasing token pays 1% to every holder at block 115 without a Transfer event.
"""

from erc20_drift import BlockRange, Checkpoint, Coverage, Transfer, localize

TOKEN, HOLDER, FRIEND = "0x" + "11" * 20, "0x" + "aa" * 20, "0x" + "bb" * 20


def block_hash(number):
    return f"0x{number:064x}"


def transfer(number, sender, recipient, amount):
    tx = f"0x{number + 10**6:064x}"
    return Transfer(1, TOKEN, number, block_hash(number), tx, 0, sender, recipient, amount)


def balance_at(number, amount):
    return Checkpoint(1, TOKEN, HOLDER, number, block_hash(number), amount)


TRANSFERS = [transfer(105, FRIEND, HOLDER, 250), transfer(108, HOLDER, FRIEND, 100)]
COVERAGE = Coverage(
    chain_id=1,
    token=TOKEN,
    ranges=(BlockRange(101, 120),),
    block_hashes={n: block_hash(n) for n in range(100, 121)},
)

for name, closing in (("conventional", 1150), ("rebasing", 1162)):
    checkpoints = [balance_at(100, 1000), balance_at(110, 1150), balance_at(120, closing)]
    report = localize(checkpoints, TRANSFERS, COVERAGE)
    print(f"{name:13} {report.overall.status!s:12} residual {report.overall.residual_raw:+d}")
    if report.earliest_discrepancy:
        first = report.earliest_discrepancy
        print(f"{'':13} starts after block {first.opening.block_number}")
    if report.overall.residual_raw != closing - 1150:
        raise SystemExit("unexpected outcome")
