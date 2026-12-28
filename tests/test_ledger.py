from dataclasses import replace

import pytest

from erc20_drift import (
    ZERO_ADDRESS,
    BlockRange,
    Checkpoint,
    Coverage,
    InputError,
    Status,
    Transfer,
    localize,
    reconcile,
)

TOKEN, HOLDER, FRIEND = "0x" + "11" * 20, "0x" + "aa" * 20, "0x" + "bb" * 20


def block_hash(number):
    return f"0x{number:064x}"


def move(number, sender, recipient, amount, log_index=0, tx=None):
    tx_hash = block_hash(tx or number + 10**6)
    return Transfer(
        1, TOKEN, number, block_hash(number), tx_hash, log_index, sender, recipient, amount
    )


def at(number, balance):
    return Checkpoint(1, TOKEN, HOLDER, number, block_hash(number), balance)


def covering(*ranges, hashes=range(90, 131)):
    return Coverage(
        1, TOKEN, tuple(BlockRange(*r) for r in ranges), {n: block_hash(n) for n in hashes}
    )


FULL = covering((101, 120))
MOVES = [move(105, FRIEND, HOLDER, 250), move(108, HOLDER, FRIEND, 100)]


def test_playbook_example():
    report = reconcile(opening=at(100, 1000), closing=at(120, 1162), transfers=MOVES, coverage=FULL)
    assert (report.received_raw, report.sent_raw, report.expected_raw) == (250, 100, 1150)
    assert (report.residual_raw, report.status) == (12, Status.UNEXPLAINED)
    assert len(report.explanations) == 3
    assert not any(item.supporting for item in report.explanations)


def test_exact_match_has_no_explanations():
    report = reconcile(at(100, 1000), at(120, 1150), MOVES, FULL)
    assert (report.residual_raw, report.status, report.explanations) == (0, Status.RECONCILED, ())


def test_boundaries_are_after_opening_and_including_closing():
    moves = [move(n, FRIEND, HOLDER, 1) for n in (99, 100, 101, 120, 121)]
    report = reconcile(at(100, 0), at(120, 2), moves, FULL)
    assert (report.transfer_count, report.status) == (2, Status.RECONCILED)


def test_self_zero_and_multiple_transfers_in_one_transaction():
    moves = [
        move(105, HOLDER, HOLDER, 500, 0, tx=7),
        move(105, FRIEND, HOLDER, 0, 1, tx=7),
        move(105, FRIEND, HOLDER, 3, 2, tx=7),
        move(105, FRIEND, HOLDER, 3, 3, tx=7),
        move(105, FRIEND, FRIEND, 9, 4, tx=7),
    ]
    report = reconcile(at(100, 10), at(120, 16), moves, FULL)
    assert report.status is Status.RECONCILED
    assert (report.transfer_count, report.self_transfer_count) == (4, 1)
    assert report.repeated_rows == ()


def test_mint_and_burn():
    moves = [move(105, ZERO_ADDRESS, HOLDER, 50), move(106, HOLDER, ZERO_ADDRESS, 20)]
    assert reconcile(at(100, 0), at(120, 30), moves, FULL).status is Status.RECONCILED


def test_opposite_errors_cancel_overall_but_are_both_found():
    report = localize([at(120, 1000), at(100, 1000), at(110, 1012)], [], FULL)
    assert (report.overall.residual_raw, report.overall.status) == (0, Status.RECONCILED)
    assert [item.residual_raw for item in report.discrepancies] == [12, -12]
    assert report.earliest_discrepancy.closing.block_number == 110


def test_gap_is_incomplete_even_when_endpoints_match():
    report = reconcile(at(100, 5), at(120, 5), [], covering((101, 105), (111, 120)))
    assert (report.status, report.residual_raw) == (Status.INCOMPLETE, 0)
    assert report.problems == ("blocks 106-110 are not covered by the export",)


def test_unknown_balance_gives_no_residual():
    report = reconcile(at(100, None), at(120, 5), MOVES, FULL)
    assert (report.status, report.residual_raw, report.expected_raw) == (Status.UNKNOWN, None, None)


def test_unavailable_checkpoints_are_listed_and_bridged():
    report = localize([at(100, 0), at(110, None), at(120, 7)], [], FULL)
    assert [c.block_number for c in report.unavailable] == [110]
    assert [i.residual_raw for i in report.intervals] == [7]


def test_repeated_rows_are_counted_as_supplied_and_reported():
    debit = move(108, HOLDER, FRIEND, 100)
    report = reconcile(at(100, 1000), at(120, 900), [debit, replace(debit)], FULL)
    assert (report.residual_raw, report.status) == (100, Status.UNEXPLAINED)
    assert report.residual_without_repeats_raw == 0
    assert report.explanations[0].cause == "repeated ledger rows"
    assert len(report.repeated_rows) == 1


def test_conflicting_identity_invalidates_the_interval():
    rows = [move(105, FRIEND, HOLDER, 1), move(105, FRIEND, HOLDER, 2)]
    report = reconcile(at(100, 0), at(120, 3), rows, FULL)
    assert (report.status, report.residual_raw) == (Status.INVALID, None)


def test_two_branches_are_invalid():
    forked = replace(MOVES[0], block_hash="0x" + "ff" * 32)
    for rows in ([forked], [MOVES[0], replace(forked, log_index=5)]):
        assert reconcile(at(100, 0), at(120, 0), rows, FULL).status is Status.INVALID
    stale = replace(at(120, 0), block_hash="0x" + "ee" * 32)
    assert reconcile(at(100, 0), stale, [], FULL).status is Status.INVALID


def test_unvouched_hash_is_incomplete():
    report = reconcile(at(100, 0), at(120, 0), [], covering((101, 120), hashes=[100]))
    assert report.status is Status.INCOMPLETE
    assert "no hash for block 120" in report.problems[0]


def test_huge_amounts_stay_exact():
    big = 2**256 - 1
    report = reconcile(at(100, 0), at(120, big), [move(105, FRIEND, HOLDER, big - 1)], FULL)
    assert report.residual_raw == 1
    assert report.as_dict()["closing_raw"] == str(big)


@pytest.mark.parametrize(
    "call",
    [
        lambda: reconcile(at(120, 0), at(100, 0), [], FULL),
        lambda: reconcile(at(100, 0), replace(at(120, 0), holder=FRIEND), [], FULL),
        lambda: reconcile(at(100, 0), at(120, 0), [replace(MOVES[0], token=FRIEND)], FULL),
        lambda: reconcile(at(100, 0), at(120, 0), [replace(MOVES[0], chain_id=2)], FULL),
        lambda: reconcile(at(100, 0), at(120, 0), [], replace(FULL, token=FRIEND)),
        lambda: replace(at(100, 0), holder=ZERO_ADDRESS),
        lambda: at(100, 1.0),
        lambda: at(100, True),
        lambda: at(100, -1),
        lambda: at(100, 2**256),
        lambda: BlockRange(5, 4),
        lambda: localize([at(100, 0)], [], FULL),
        lambda: localize([at(100, 0), at(100, 1)], [], FULL),
    ],
)
def test_bad_inputs_are_rejected(call):
    with pytest.raises(InputError):
        call()


def test_gaps_with_overlapping_and_unordered_ranges():
    ranges = (BlockRange(8, 9), BlockRange(1, 5), BlockRange(2, 3))
    found = replace(FULL, ranges=ranges).gaps(1, 12)
    assert found == [BlockRange(6, 7), BlockRange(10, 12)]
    assert replace(FULL, ranges=()).gaps(1, 2) == [BlockRange(1, 2)]
