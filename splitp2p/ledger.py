# Copyright 2025 ecki
# SPDX-License-Identifier: Apache-2.0

"""
Splitting amounts, balances and suggested payments.

All amounts are integers in the smallest unit of the group currency. People are
identified by their public key. Every device must come to the same result, down
to who pays the last cent.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from splitp2p.records import (
    MAX_SHARES,
    PERCENT_TOTAL,
    SPLIT_AMOUNTS,
    SPLIT_EQUAL,
    SPLIT_PERCENT,
    Expense,
    Record,
    Settlement,
    Share,
)

Balances = dict[bytes, int]  # positive: gets money back


class SplitError(ValueError):
    """The message is meant for the user."""


def split(
    amount: int, mode: int, parts: Mapping[bytes, int], record_id: bytes
) -> tuple[Share, ...]:
    """
    Divides an amount. `parts` holds each person's input: an amount, basis
    points or a number of shares; for an equal split it is ignored.

    The id of the expense decides who pays spare cents, so it is not always the
    same person.
    """
    if not 1 <= len(parts) <= MAX_SHARES:
        raise SplitError(f"Select between 1 and {MAX_SHARES} people.")
    people = sorted(parts)
    if mode == SPLIT_AMOUNTS:
        if sum(parts.values()) != amount:
            raise SplitError("The individual amounts do not add up to the total.")
        return tuple(Share(p, parts[p]) for p in people)
    weights = [1 if mode == SPLIT_EQUAL else parts[p] for p in people]
    total = sum(weights)
    if mode == SPLIT_PERCENT and total != PERCENT_TOTAL:
        raise SplitError("The percentages must add up to 100.")
    if total == 0:
        raise SplitError("The shares must not all be zero.")

    n = len(people)
    amounts, remainders = map(list, zip(*(divmod(amount * w, total) for w in weights), strict=True))
    start = int.from_bytes(record_id[:8]) % n
    # Largest remainder first; fewer than n units are left
    order = sorted(range(n), key=lambda i: (-remainders[i], (i - start) % n))
    for i in order[: amount - sum(amounts)]:
        amounts[i] += 1
    inputs = [None if mode == SPLIT_EQUAL else w for w in weights]
    return tuple(map(Share, people, amounts, inputs))


def compute_balances(records: Iterable[Record]) -> Balances:
    """Net balance per person. The sum is always zero."""
    result: Balances = {}

    def add(who: bytes, amount: int) -> None:
        result[who] = result.get(who, 0) + amount

    for record in records:
        match record.content:
            case Expense() as e:
                # The payer gets the credit, not the author of the record
                add(e.payer, e.amount)
                for share in e.shares:
                    add(share.who, -share.amount)
            case Settlement() as s:
                add(s.sender, s.amount)
                add(s.receiver, -s.amount)
    return result


@dataclass(frozen=True)
class Transfer:
    """A suggested payment. Not stored anywhere."""

    debtor: bytes
    creditor: bytes
    amount: int


def suggest_settlements(balances: Balances) -> list[Transfer]:
    """
    Repeatedly lets the largest debtor pay the largest creditor; ties go to the
    smaller key. At most n - 1 payments, not necessarily the minimum.
    """
    if sum(balances.values()):
        raise ValueError("the balances do not add up to zero")
    open_balances = {k: b for k, b in balances.items() if b}
    result = []
    while open_balances:
        debtor = min(open_balances, key=lambda k: (open_balances[k], k))
        creditor = min(open_balances, key=lambda k: (-open_balances[k], k))
        amount = min(-open_balances[debtor], open_balances[creditor])
        result.append(Transfer(debtor, creditor, amount))
        for who, change in ((debtor, amount), (creditor, -amount)):
            open_balances[who] += change
            if not open_balances[who]:
                del open_balances[who]
    return result
