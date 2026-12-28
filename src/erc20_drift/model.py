"""Validated inputs. All amounts are raw token units held as integers."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

# keccak256("Transfer(address,address,uint256)")
TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
ZERO_ADDRESS = "0x" + "00" * 20
MAX_UINT256 = 2**256 - 1

_HEX = re.compile(r"0x(?:[0-9a-fA-F]{2})*\Z")
_QUANTITY = re.compile(r"0x[0-9a-fA-F]{1,64}\Z")
_DECIMAL = re.compile(r"[0-9]{1,78}\Z", re.ASCII)


class InputError(ValueError):
    """An input is malformed or does not belong to this reconciliation."""


class UnsupportedTransferError(InputError):
    """A log uses the Transfer topic but not the conventional ERC-20 layout."""


def hex_bytes(value: object, size: int | None, where: str) -> str:
    """Validate hex data and return it in lowercase."""
    if not isinstance(value, str) or _HEX.match(value) is None:
        raise InputError(f"{where} must be 0x-prefixed hex bytes")
    if size is not None and len(value) != 2 + 2 * size:
        raise InputError(f"{where} must be {size} bytes")
    return value.lower()


def quantity(value: object, where: str) -> int:
    """Accept an integer, a decimal string or a 0x quantity, up to uint256."""
    number = -1
    if isinstance(value, int) and not isinstance(value, bool):
        number = value
    elif isinstance(value, str) and _QUANTITY.match(value):
        number = int(value, 16)
    elif isinstance(value, str) and _DECIMAL.match(value):
        number = int(value)
    if not 0 <= number <= MAX_UINT256:
        raise InputError(f"{where} must be an integer from 0 to 2**256-1, never a float")
    return number


def _normalize(target: object, name: str, value: object) -> None:
    object.__setattr__(target, name, value)


@dataclass(frozen=True)
class Checkpoint:
    """A balance read after a block. ``balance_raw`` is None when it is unavailable."""

    chain_id: int
    token: str
    holder: str
    block_number: int
    block_hash: str
    balance_raw: int | None

    def __post_init__(self) -> None:
        _normalize(self, "chain_id", quantity(self.chain_id, "checkpoint.chain_id"))
        _normalize(self, "token", hex_bytes(self.token, 20, "checkpoint.token"))
        _normalize(self, "holder", hex_bytes(self.holder, 20, "checkpoint.holder"))
        _normalize(self, "block_number", quantity(self.block_number, "checkpoint.block_number"))
        _normalize(self, "block_hash", hex_bytes(self.block_hash, 32, "checkpoint.block_hash"))
        if self.balance_raw is not None:
            _normalize(self, "balance_raw", quantity(self.balance_raw, "checkpoint.balance_raw"))
        if self.holder == ZERO_ADDRESS:
            raise InputError("checkpoint.holder cannot be the zero address")


@dataclass(frozen=True)
class Transfer:
    """One row of your transfer ledger."""

    chain_id: int
    token: str
    block_number: int
    block_hash: str
    transaction_hash: str
    log_index: int
    sender: str
    recipient: str
    amount_raw: int

    def __post_init__(self) -> None:
        for name in ("chain_id", "block_number", "log_index", "amount_raw"):
            _normalize(self, name, quantity(getattr(self, name), f"transfer.{name}"))
        for name, size in (
            ("token", 20),
            ("sender", 20),
            ("recipient", 20),
            ("block_hash", 32),
            ("transaction_hash", 32),
        ):
            _normalize(self, name, hex_bytes(getattr(self, name), size, f"transfer.{name}"))

    @property
    def identity(self) -> tuple[int, str, int]:
        """Where the log occurred. A transaction hash alone is not an identity."""
        return self.chain_id, self.block_hash, self.log_index

    @classmethod
    def from_log(cls, log: Mapping[str, Any], *, chain_id: int) -> Transfer:
        """Decode a JSON-RPC log, rejecting ERC-721 and other look-alikes."""
        if log.get("removed", False) is not False:
            raise InputError("log is marked as removed; supply logs from one branch only")
        topics = log.get("topics")
        if not isinstance(topics, (list, tuple)):
            raise InputError("log.topics must be a list")
        words = [hex_bytes(topic, 32, f"log.topics[{i}]") for i, topic in enumerate(topics)]
        if words[:1] != [TRANSFER_TOPIC]:
            raise UnsupportedTransferError("log is not a Transfer(address,address,uint256) event")
        data = hex_bytes(log.get("data"), None, "log.data")
        if len(words) == 4 and data == "0x":
            raise UnsupportedTransferError("log has the ERC-721 layout (three indexed arguments)")
        if len(words) != 3 or len(data) != 66:
            raise UnsupportedTransferError(
                "log needs two indexed addresses and a 32-byte amount to be an ERC-20 transfer"
            )
        if any(word[2:26] != "0" * 24 for word in words[1:]):
            raise UnsupportedTransferError("an indexed argument is not a padded address")
        return cls(
            chain_id=chain_id,
            token=log.get("address"),  # type: ignore[arg-type]
            block_number=log.get("blockNumber"),  # type: ignore[arg-type]
            block_hash=log.get("blockHash"),  # type: ignore[arg-type]
            transaction_hash=log.get("transactionHash"),  # type: ignore[arg-type]
            log_index=log.get("logIndex"),  # type: ignore[arg-type]
            sender="0x" + words[1][26:],
            recipient="0x" + words[2][26:],
            amount_raw=int(data, 16),
        )


@dataclass(frozen=True, order=True)
class BlockRange:
    """Blocks ``first`` to ``last`` inclusive."""

    first: int
    last: int

    def __post_init__(self) -> None:
        _normalize(self, "first", quantity(self.first, "range.first"))
        _normalize(self, "last", quantity(self.last, "range.last"))
        if self.first > self.last:
            raise InputError(f"range {self.first}-{self.last} is reversed")

    def __str__(self) -> str:
        return str(self.first) if self.first == self.last else f"{self.first}-{self.last}"


@dataclass(frozen=True)
class Coverage:
    """Which blocks your export completely covers, on which branch.

    ``block_hashes`` must name the hash of every block that holds a transfer or checkpoint.
    """

    chain_id: int
    token: str
    ranges: tuple[BlockRange, ...]
    block_hashes: Mapping[int, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _normalize(self, "chain_id", quantity(self.chain_id, "coverage.chain_id"))
        _normalize(self, "token", hex_bytes(self.token, 20, "coverage.token"))
        _normalize(self, "ranges", tuple(sorted(self.ranges)))
        hashes = {
            quantity(number, "coverage block number"): hex_bytes(
                value, 32, f"coverage.block_hashes[{number}]"
            )
            for number, value in self.block_hashes.items()
        }
        if len(set(hashes.values())) != len(hashes):
            raise InputError("coverage.block_hashes uses one hash for two heights")
        _normalize(self, "block_hashes", hashes)

    def gaps(self, first: int, last: int) -> list[BlockRange]:
        """Return the parts of ``first`` to ``last`` that no range covers."""
        missing, cursor = [], first
        for covered in self.ranges:
            if covered.last < cursor:
                continue
            if covered.first > last:
                break
            if covered.first > cursor:
                missing.append(BlockRange(cursor, covered.first - 1))
            cursor = covered.last + 1
        if cursor <= last:
            missing.append(BlockRange(cursor, last))
        return missing
