import json
import subprocess
import sys
from pathlib import Path

import pytest
from eth_utils import keccak

from erc20_drift import TRANSFER_TOPIC, InputError, Transfer, UnsupportedTransferError
from erc20_drift.cli import main

TOKEN, HOLDER, FRIEND = "0x" + "11" * 20, "0x" + "aA" * 20, "0x" + "bb" * 20


def block_hash(number):
    return f"0x{number:064x}"


def raw_log(**changes):
    return {
        "address": TOKEN,
        "topics": [TRANSFER_TOPIC, "0x" + "00" * 12 + FRIEND[2:], "0x" + "00" * 12 + HOLDER[2:]],
        "data": f"0x{250:064x}",
        "blockNumber": "0x69",
        "blockHash": block_hash(105),
        "transactionHash": block_hash(7),
        "transactionIndex": "0x0",
        "logIndex": "0x3",
        "removed": False,
        **changes,
    }


def test_topic_constant():
    assert "0x" + keccak(text="Transfer(address,address,uint256)").hex() == TRANSFER_TOPIC


def test_from_log():
    transfer = Transfer.from_log(raw_log(), chain_id=1)
    assert (transfer.recipient, transfer.amount_raw) == (HOLDER.lower(), 250)
    assert (transfer.block_number, transfer.log_index) == (105, 3)


TOPICS = raw_log()["topics"]


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"topics": [*TOPICS, block_hash(1)], "data": "0x"}, "ERC-721"),
        ({"topics": TOPICS[:1], "data": "0x" + "00" * 96}, "two indexed addresses"),
        ({"data": "0x"}, "32-byte amount"),
        ({"topics": [block_hash(1), *TOPICS[1:]]}, "not a Transfer"),
        ({"topics": []}, "not a Transfer"),
        ({"topics": [TOPICS[0], "0x" + "ff" * 32, TOPICS[2]]}, "padded address"),
    ],
)
def test_look_alike_events_are_unsupported(changes, message):
    with pytest.raises(UnsupportedTransferError, match=message):
        Transfer.from_log(raw_log(**changes), chain_id=1)


def test_removed_logs_are_rejected():
    with pytest.raises(InputError, match="removed"):
        Transfer.from_log(raw_log(removed=True), chain_id=1)


@pytest.fixture
def run(tmp_path, capsys):
    def go(closing, rows=None, last=120, **changes):
        rows = [raw_log()] if rows is None else rows
        scope = {
            "schema_version": 1,
            "chain_id": 1,
            "token": TOKEN,
            "holder": HOLDER,
            "checkpoints": [
                {"block_number": 100, "block_hash": block_hash(100), "balance_raw": "1000"},
                {"block_number": 120, "block_hash": block_hash(120), "balance_raw": closing},
            ],
            "coverage": {
                "ranges": [{"first": 101, "last": last}],
                "block_hashes": {str(n): block_hash(n) for n in (100, 105, 120)},
            },
            **changes,
        }
        paths = [tmp_path / name for name in ("scope.json", "rows.jsonl", "report.json")]
        paths[0].write_text(json.dumps(scope), encoding="utf-8")
        paths[1].write_text("\n".join(map(json.dumps, rows)) + "\n", encoding="utf-8")
        paths[2].unlink(missing_ok=True)
        command = ["reconcile", "--scope", str(paths[0]), "--transfers", str(paths[1])]
        code = main([*command, "--out", str(paths[2])])
        report = json.loads(paths[2].read_text(encoding="utf-8")) if paths[2].exists() else None
        return code, report, capsys.readouterr()

    return go


def test_exit_codes(run):
    assert run("1250")[0] == 0
    code, report, output = run("1262")
    assert code == 1
    assert report["overall"]["residual_raw"] == "12"
    assert "none is confirmed" in output.out
    assert run("1250", last=119)[0] == 3
    assert run(None)[0] == 3
    conflicting = [raw_log(), raw_log(data=f"0x{1:064x}")]
    assert run("1250", rows=conflicting)[0] == 2


def test_normalized_rows_and_exact_round_trip(run):
    amount = 2**200 + 1
    row = {
        "block_number": 105,
        "block_hash": block_hash(105),
        "transaction_hash": block_hash(7),
        "log_index": 3,
        "sender": FRIEND,
        "recipient": HOLDER,
        "amount_raw": str(amount),
    }
    code, report, _ = run(str(amount + 1000), rows=[row])
    assert code == 0
    assert int(report["overall"]["received_raw"]) == amount


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"rows": [raw_log(data="0x")]}, "rows.jsonl:1: log needs two indexed"),
        ({"rows": [raw_log(chainId=5)]}, "another token"),
        ({"rows": [[]]}, "must be a JSON object"),
        ({"schema_version": 9}, "schema_version"),
        ({"coverage": {}}, "coverage must be"),
        ({"coverage": {"ranges": 1, "block_hashes": {}}}, "coverage.ranges"),
        ({"checkpoints": []}, "at least two"),
        ({"holder": "0x"}, "20 bytes"),
    ],
)
def test_invalid_input_exits_2(run, options, message):
    code, report, output = run("1250", **options)
    assert (code, report) == (2, None)
    assert message in output.err


def test_float_balances_are_rejected(run):
    code, _, output = run(1250.0)
    assert code == 2
    assert "never a float" in output.err


def test_demo():
    demo = Path(__file__).parent.parent / "examples" / "demo.py"
    run = subprocess.run([sys.executable, str(demo)], capture_output=True, text=True, check=True)
    assert "UNEXPLAINED  residual +12" in run.stdout
    assert "starts after block 110" in run.stdout
