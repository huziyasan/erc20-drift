"""Read the file formats used by the command line tool."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from .model import BlockRange, Checkpoint, Coverage, InputError, Transfer, quantity

SCHEMA_VERSION = 1
MAX_SCOPE_BYTES = 100_000_000
MAX_LINE_BYTES = 1_000_000
DEFAULT_MAX_BYTES = 2 * 1024 * 1024 * 1024

_TRANSFER_FIELDS = (
    "block_number",
    "block_hash",
    "transaction_hash",
    "log_index",
    "sender",
    "recipient",
    "amount_raw",
)


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise InputError("a JSON object repeats a field name")
    return result


def _object(raw: bytes, where: str) -> dict[str, Any]:
    try:
        value = json.loads(raw, object_pairs_hook=_unique)
    except InputError as error:
        raise InputError(f"{where}: {error}") from error
    except (ValueError, RecursionError) as error:
        raise InputError(f"{where}: not valid JSON ({type(error).__name__})") from error
    if not isinstance(value, dict):
        raise InputError(f"{where} must be a JSON object")
    return value


def _objects(value: object, where: str) -> list[dict[str, Any]]:
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise InputError(f"{where} must be a list of objects")
    return value


def load_scope(path: Path) -> tuple[list[Checkpoint], Coverage]:
    """Read the checkpoints and coverage manifest."""
    with path.open("rb") as stream:
        raw = stream.read(MAX_SCOPE_BYTES + 1)
    if len(raw) > MAX_SCOPE_BYTES:
        raise InputError(f"{path.name} is larger than {MAX_SCOPE_BYTES} bytes")
    scope = _object(raw, path.name)
    version = scope.get("schema_version")
    if type(version) is not int or version != SCHEMA_VERSION:
        raise InputError(f"schema_version must be {SCHEMA_VERSION}")
    subject = {name: scope.get(name) for name in ("chain_id", "token")}
    checkpoints = [
        Checkpoint(
            **subject,  # type: ignore[arg-type]
            holder=scope.get("holder"),  # type: ignore[arg-type]
            block_number=item.get("block_number"),  # type: ignore[arg-type]
            block_hash=item.get("block_hash"),  # type: ignore[arg-type]
            balance_raw=item.get("balance_raw"),
        )
        for item in _objects(scope.get("checkpoints"), "checkpoints")
    ]
    coverage = scope.get("coverage")
    if not isinstance(coverage, dict) or not isinstance(coverage.get("block_hashes"), dict):
        raise InputError("coverage must be an object with ranges and block_hashes")
    hashes: dict[int, str] = {}
    for number, block_hash in coverage["block_hashes"].items():
        height = quantity(number, "coverage block number")
        if height in hashes:
            raise InputError(f"coverage.block_hashes lists block {height} twice")
        hashes[height] = block_hash
    return checkpoints, Coverage(
        **subject,  # type: ignore[arg-type]
        ranges=tuple(
            BlockRange(item.get("first"), item.get("last"))  # type: ignore[arg-type]
            for item in _objects(coverage.get("ranges"), "coverage.ranges")
        ),
        block_hashes=hashes,
    )


def read_transfers(
    path: Path, *, chain_id: int, token: str, max_bytes: int = DEFAULT_MAX_BYTES
) -> Iterator[Transfer]:
    """Yield transfers from JSON Lines holding raw logs or normalized rows."""
    size = 0
    with path.open("rb") as stream:
        number = 0
        while line := stream.readline(MAX_LINE_BYTES + 1):
            number += 1
            where = f"{path.name}:{number}"
            size += len(line)
            if len(line) > MAX_LINE_BYTES:
                raise InputError(f"{where} is longer than {MAX_LINE_BYTES} bytes")
            if size > max_bytes:
                raise InputError(f"{path.name} is larger than the {max_bytes} byte limit")
            if not line.strip():
                continue
            row = _object(line, where)
            try:
                if "topics" in row:
                    claimed = quantity(row.get("chainId", chain_id), "log.chainId")
                    yield Transfer.from_log(row, chain_id=claimed)
                else:
                    yield Transfer(
                        chain_id=row.get("chain_id", chain_id),
                        token=row.get("token", token),
                        **{name: row.get(name) for name in _TRANSFER_FIELDS},  # type: ignore[arg-type]
                    )
            except InputError as error:
                raise type(error)(f"{where}: {error}") from error
