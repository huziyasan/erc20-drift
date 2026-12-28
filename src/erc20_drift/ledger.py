"""Exact interval accounting."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import Enum
from itertools import pairwise
from typing import Any

from .model import Checkpoint, Coverage, InputError, Transfer


class Status(str, Enum):
    """What the supplied evidence supports."""

    RECONCILED = "RECONCILED"
    UNEXPLAINED = "UNEXPLAINED"
    INCOMPLETE = "INCOMPLETE"
    UNKNOWN = "UNKNOWN"
    INVALID = "INVALID"

    def __str__(self) -> str:
        return self.value


@dataclass(frozen=True)
class Explanation:
    """A possible cause. It is never asserted to be the actual one."""

    cause: str
    supporting: tuple[str, ...]
    missing: tuple[str, ...]


@dataclass(frozen=True)
class IntervalReport:
    """The reconciliation of one interval."""

    opening: Checkpoint
    closing: Checkpoint
    status: Status
    received_raw: int
    sent_raw: int
    expected_raw: int | None
    residual_raw: int | None
    transfer_count: int
    self_transfer_count: int
    repeated_rows: tuple[Transfer, ...]
    residual_without_repeats_raw: int | None
    problems: tuple[str, ...]
    explanations: tuple[Explanation, ...]

    def as_dict(self) -> dict[str, Any]:
        """Return JSON-safe data. Amounts are decimal strings, so no reader can round them."""

        def text(value: int | None) -> str | None:
            return None if value is None else str(value)

        return {
            "from_block": self.opening.block_number,
            "to_block": self.closing.block_number,
            "status": str(self.status),
            "opening_raw": text(self.opening.balance_raw),
            "received_raw": text(self.received_raw),
            "sent_raw": text(self.sent_raw),
            "expected_raw": text(self.expected_raw),
            "closing_raw": text(self.closing.balance_raw),
            "residual_raw": text(self.residual_raw),
            "transfer_count": self.transfer_count,
            "self_transfer_count": self.self_transfer_count,
            "repeated_rows": [
                {
                    "block_number": row.block_number,
                    "block_hash": row.block_hash,
                    "transaction_hash": row.transaction_hash,
                    "log_index": row.log_index,
                    "amount_raw": text(row.amount_raw),
                }
                for row in self.repeated_rows
            ],
            "residual_without_repeats_raw": text(self.residual_without_repeats_raw),
            "problems": list(self.problems),
            "possible_explanations": [
                {
                    "cause": item.cause,
                    "supporting": list(item.supporting),
                    "missing": list(item.missing),
                }
                for item in self.explanations
            ],
        }


@dataclass(frozen=True)
class SequenceReport:
    """Every adjacent interval between available checkpoints."""

    overall: IntervalReport
    intervals: tuple[IntervalReport, ...]
    unavailable: tuple[Checkpoint, ...]

    @property
    def discrepancies(self) -> tuple[IntervalReport, ...]:
        """Intervals with a nonzero residual, earliest first."""
        return tuple(item for item in self.intervals if item.residual_raw)

    @property
    def earliest_discrepancy(self) -> IntervalReport | None:
        return self.discrepancies[0] if self.discrepancies else None

    def as_dict(self) -> dict[str, Any]:
        return {
            "overall": self.overall.as_dict(),
            "intervals": [item.as_dict() for item in self.intervals],
            "discrepant_intervals": [
                [item.opening.block_number, item.closing.block_number]
                for item in self.discrepancies
            ],
            "unavailable_checkpoints": [item.block_number for item in self.unavailable],
        }


def _same_subject(opening: Checkpoint, closing: Checkpoint, coverage: Coverage) -> None:
    subject = (opening.chain_id, opening.token)
    if (closing.chain_id, closing.token) != subject or opening.holder != closing.holder:
        raise InputError("both checkpoints must share one chain, token and holder")
    if (coverage.chain_id, coverage.token) != subject:
        raise InputError("coverage describes another chain or token")
    if opening.block_number >= closing.block_number:
        raise InputError("the closing checkpoint must come after the opening checkpoint")


def _branch_problems(
    opening: Checkpoint, closing: Checkpoint, rows: Sequence[Transfer], coverage: Coverage
) -> tuple[list[str], list[str]]:
    """Return contradictions, and hashes that the manifest does not vouch for."""
    seen: dict[int, set[str]] = {}
    blocks = [(item.block_number, item.block_hash) for item in (opening, closing)]
    blocks += [(row.block_number, row.block_hash) for row in rows]
    for height, block_hash in blocks:
        seen.setdefault(height, set()).add(block_hash)
    conflicts, unverified = [], []
    for number, hashes in sorted(seen.items()):
        known = coverage.block_hashes.get(number)
        if len(hashes) > 1 or (known is not None and hashes != {known}):
            conflicts.append(f"block {number} appears with more than one hash")
        elif known is None:
            unverified.append(f"the manifest gives no hash for block {number}")
    return conflicts, unverified


def _explain(
    residual: int, gaps: Sequence[str], repeats: Sequence[Transfer], without_repeats: int
) -> tuple[Explanation, ...]:
    if not residual:
        return ()
    direction = "incoming" if residual > 0 else "outgoing"
    found = []
    if repeats:
        effect = f"without the repeats the residual would be {without_repeats:+d}"
        found.append(
            Explanation("repeated ledger rows", (f"{len(repeats)} repeated row(s); {effect}",), ())
        )
    found += [
        Explanation(
            f"missing {direction} transfer rows",
            tuple(gaps),
            () if gaps else ("an independent transfer export for the same blocks",),
        ),
        Explanation(
            "a balance change without a Transfer event, such as a rebase or a fee",
            (),
            ("the token's share balance and conversion rate at both checkpoints",),
        ),
        Explanation(
            "an incorrect checkpoint",
            (),
            ("a second balance reading at the same block hashes",),
        ),
    ]
    return tuple(found)


def reconcile(
    opening: Checkpoint,
    closing: Checkpoint,
    transfers: Iterable[Transfer],
    coverage: Coverage,
) -> IntervalReport:
    """Compare a balance change with the transfers after ``opening`` up to ``closing``.

    Rows are counted exactly as supplied. A repeated row is reported, never removed, and no
    transfer is ever invented to make the ledger match.
    """
    _same_subject(opening, closing, coverage)
    holder = opening.holder
    rows = []
    for row in transfers:
        if (row.chain_id, row.token) != (opening.chain_id, opening.token):
            raise InputError(
                f"transfer at block {row.block_number} log {row.log_index} is for another token"
            )
        if opening.block_number < row.block_number <= closing.block_number:
            rows.append(row)

    first_seen: dict[tuple[int, str, int], Transfer] = {}
    repeats, conflicts = [], []
    for row in rows:
        known = first_seen.setdefault(row.identity, row)
        if known is row:
            continue
        if known == row:
            repeats.append(row)
        else:
            conflicts.append(
                f"block {row.block_number} log {row.log_index} appears with different values"
            )

    def totals(items: Iterable[Transfer]) -> tuple[int, int]:
        received = sent = 0
        for item in items:
            received += item.amount_raw if item.recipient == holder else 0
            sent += item.amount_raw if item.sender == holder else 0
        return received, sent

    mine = [row for row in rows if holder in (row.sender, row.recipient)]
    my_repeats = tuple(row for row in repeats if holder in (row.sender, row.recipient))
    received, sent = totals(mine)
    branch, unverified = _branch_problems(opening, closing, rows, coverage)
    conflicts += branch
    gaps = [
        f"blocks {gap} are not covered by the export"
        for gap in coverage.gaps(opening.block_number + 1, closing.block_number)
    ]

    expected = residual = without_repeats = None
    explanations: tuple[Explanation, ...] = ()
    problems = [*conflicts, *gaps, *unverified]
    if conflicts:
        status = Status.INVALID
    elif opening.balance_raw is None or closing.balance_raw is None:
        status = Status.UNKNOWN
        missing = [c.block_number for c in (opening, closing) if c.balance_raw is None]
        problems.insert(0, f"no balance is available at block {', '.join(map(str, missing))}")
    else:
        expected = opening.balance_raw + received - sent
        residual = closing.balance_raw - expected
        extra_in, extra_out = totals(my_repeats)
        without_repeats = residual + extra_in - extra_out
        explanations = _explain(residual, gaps, my_repeats, without_repeats)
        if gaps or unverified:
            status = Status.INCOMPLETE
        else:
            status = Status.UNEXPLAINED if residual else Status.RECONCILED
    return IntervalReport(
        opening=opening,
        closing=closing,
        status=status,
        received_raw=received,
        sent_raw=sent,
        expected_raw=expected,
        residual_raw=residual,
        transfer_count=len(mine),
        self_transfer_count=sum(row.sender == row.recipient for row in mine),
        repeated_rows=my_repeats,
        residual_without_repeats_raw=without_repeats,
        problems=tuple(problems),
        explanations=explanations,
    )


def localize(
    checkpoints: Iterable[Checkpoint], transfers: Iterable[Transfer], coverage: Coverage
) -> SequenceReport:
    """Reconcile every adjacent pair of available checkpoints.

    Every interval is computed because opposite errors can cancel, which would make a
    binary search for the first bad block unreliable.
    """
    ordered = sorted(checkpoints, key=lambda item: item.block_number)
    if len(ordered) < 2:
        raise InputError("at least two checkpoints are required")
    for before, after in pairwise(ordered):
        if before.block_number == after.block_number:
            raise InputError(f"block {before.block_number} has more than one checkpoint")
    rows = list(transfers)
    available = [item for item in ordered if item.balance_raw is not None]
    return SequenceReport(
        overall=reconcile(ordered[0], ordered[-1], rows, coverage),
        intervals=tuple(
            reconcile(before, after, rows, coverage) for before, after in pairwise(available)
        ),
        unavailable=tuple(item for item in ordered if item.balance_raw is None),
    )
