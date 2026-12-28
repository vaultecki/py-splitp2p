# Copyright 2025 ecki
# SPDX-License-Identifier: Apache-2.0

"""
The records of one group in memory. Changed only by the store, after the
database has accepted the change.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterable, Iterator

from splitp2p.crypto import sha256
from splitp2p.records import (
    MAX_ORDER,
    Attachment,
    Comment,
    Expense,
    Member,
    Record,
    RecordKey,
    Settlement,
)


def digest(records: Iterable[Record]) -> bytes:
    """Checksum to compare with other devices. The order does not matter."""
    ordered = sorted(records, key=lambda r: r.key)
    return sha256(*(r.author + r.id + r.rev.to_bytes(8) + r.payload_hash for r in ordered))


class GroupState:
    """The current version of every record of one group."""

    def __init__(self) -> None:
        self._records: dict[RecordKey, Record] = {}
        self._sorted_keys: list[RecordKey] | None = None
        # Unreadable rows with the revision from their column, a mere hint
        self.damaged: dict[RecordKey, int] = {}
        # Unreadable rows whose key is broken too, so nothing can replace them
        self.damaged_keys = 0

    def records(self) -> Iterable[Record]:
        """All records including deleted and unknown ones."""
        return self._records.values()

    def get(self, key: RecordKey) -> Record | None:
        return self._records.get(key)

    def records_after(self, key: RecordKey | None) -> Iterator[Record]:
        """Sorted by author and id."""
        if self._sorted_keys is None:
            self._sorted_keys = sorted(self._records)
        start = bisect_right(self._sorted_keys, key) if key else 0
        for i in range(start, len(self._sorted_keys)):
            yield self._records[self._sorted_keys[i]]

    @property
    def rows(self) -> int:
        """Number of rows in the database."""
        return len(self._records) + len(self.damaged) + self.damaged_keys

    def insert(self, record: Record) -> None:
        self.damaged.pop(record.key, None)
        if record.key not in self._records:
            self._sorted_keys = None
        self._records[record.key] = record

    def insert_damaged(self, key: RecordKey | None, rev: int) -> None:
        if key is None:
            self.damaged_keys += 1
        else:
            self.damaged[key] = rev

    def digest(self) -> bytes:
        return digest(self.records())

    def members(self) -> dict[bytes, tuple[str, int]]:
        """Name and time of joining by public key."""
        return {
            r.author: (r.content.name, r.created_at)
            for r in self.records_after(None)
            if isinstance(r.content, Member)
        }

    def timeline(self) -> list[Record]:
        """Expenses and payments, newest first."""

        def order(r: Record) -> tuple:
            assert isinstance(r.content, Expense | Settlement)
            return r.content.date, r.created_at, r.author, r.id

        entries = [r for r in self.records() if isinstance(r.content, Expense | Settlement)]
        return sorted(entries, key=order, reverse=True)

    def threads(self) -> dict[RecordKey, list[Record]]:
        """All comments by the record they belong to, each in reading order."""

        def order(r: Record) -> tuple:
            assert isinstance(r.content, Comment)
            return r.content.order, r.created_at, r.author, r.id

        threads: dict[RecordKey, list[Record]] = {}
        comments = [r for r in self.records() if isinstance(r.content, Comment)]
        for r in sorted(comments, key=order):
            assert isinstance(r.content, Comment)
            threads.setdefault(r.content.target, []).append(r)
        return threads

    def next_comment_order(self, target: RecordKey) -> int:
        """
        A Lamport clock per thread, so an answer follows its question even if
        a device's clock is wrong.
        """
        orders = [
            r.content.order
            for r in self.records()
            if isinstance(r.content, Comment) and r.content.target == target
        ]
        return min(max(orders, default=0) + 1, MAX_ORDER)

    def attachments(self) -> dict[bytes, Attachment]:
        """All files that records of this group currently name, by their hash."""
        return {
            a.hash: a
            for r in self.records()
            if isinstance(r.content, Expense)
            for a in r.content.attachments
        }
