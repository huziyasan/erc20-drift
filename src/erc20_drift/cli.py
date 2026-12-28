"""Command line interface."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from . import __version__
from .files import DEFAULT_MAX_BYTES, load_scope, read_transfers
from .ledger import IntervalReport, SequenceReport, Status, localize
from .model import InputError

EXIT_CODES = "exit codes: 0 reconciled, 1 unexplained drift, 2 invalid input, 3 incomplete evidence"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="erc20-drift",
        description="Measure token balance changes that transfers do not explain.",
        epilog=EXIT_CODES,
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser(
        "reconcile", help="reconcile every interval between checkpoints", epilog=EXIT_CODES
    )
    command.add_argument("--scope", type=Path, required=True, help="checkpoints and coverage, JSON")
    command.add_argument("--transfers", type=Path, required=True, help="logs or rows, JSON Lines")
    command.add_argument("--out", type=Path, help="write the full JSON report here")
    command.add_argument(
        "--max-bytes", type=int, default=DEFAULT_MAX_BYTES, help="size limit for the transfers file"
    )
    return parser


def exit_code(report: SequenceReport) -> int:
    """Return the process status for a report."""
    statuses = {item.status for item in (report.overall, *report.intervals)}
    if Status.INVALID in statuses:
        return 2
    if Status.UNEXPLAINED in statuses:
        return 1
    return 0 if statuses == {Status.RECONCILED} else 3


def _line(label: str, item: IntervalReport) -> str:
    residual = "n/a" if item.residual_raw is None else f"{item.residual_raw:+d}"
    blocks = f"{item.opening.block_number}..{item.closing.block_number}"
    return f"{label:9} {blocks:24} {item.status!s:12} residual {residual}"


def render(report: SequenceReport) -> str:
    """Return the human-readable summary."""
    lines = [_line("overall", report.overall)]
    lines += [f"  {problem}" for problem in report.overall.problems]
    lines += [_line("interval", item) for item in report.intervals]
    if report.unavailable:
        blocks = ", ".join(str(item.block_number) for item in report.unavailable)
        lines.append(f"no balance available at block {blocks}")
    first = report.earliest_discrepancy
    if first is not None:
        lines.append(
            f"earliest discrepancy: after block {first.opening.block_number}, "
            f"up to block {first.closing.block_number}"
        )
        lines.append("possible explanations (none is confirmed):")
        for item in first.explanations:
            lines.append(f"  {item.cause}")
            lines += [f"    seen: {text}" for text in item.supporting]
            lines += [f"    need: {text}" for text in item.missing]
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command line interface."""
    options = _parser().parse_args(argv)
    try:
        checkpoints, coverage = load_scope(options.scope)
        rows = read_transfers(
            options.transfers,
            chain_id=coverage.chain_id,
            token=coverage.token,
            max_bytes=options.max_bytes,
        )
        report = localize(checkpoints, rows, coverage)
        if options.out is not None:
            if options.out.resolve() in {options.scope.resolve(), options.transfers.resolve()}:
                raise InputError("--out would overwrite an input file")
            document = {
                "schema_version": 1,
                "tool_version": __version__,
                "chain_id": coverage.chain_id,
                "token": coverage.token,
                "holder": checkpoints[0].holder,
                "inputs": {"scope": options.scope.name, "transfers": options.transfers.name},
                **report.as_dict(),
            }
            options.out.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    except (InputError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    print(render(report))
    return exit_code(report)
