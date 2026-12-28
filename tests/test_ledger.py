# Copyright 2025 ecki
# SPDX-License-Identifier: Apache-2.0

import random

import pytest

from splitp2p.ledger import SplitError, Transfer, compute_balances, split, suggest_settlements
from splitp2p.records import SPLIT_AMOUNTS, SPLIT_EQUAL, SPLIT_PERCENT, SPLIT_SHARES, Settlement
from tests.helpers import Person, expense, new_store

A, B, C = b"a" * 32, b"b" * 32, b"c" * 32


def _amounts(*args):
    return {s.who: s.amount for s in split(*args)}


def test_spare_cents_depend_on_the_expense():
    seen = set()
    for i in range(3):
        amounts = _amounts(1000, SPLIT_EQUAL, dict.fromkeys((A, B, C), 1), i.to_bytes(8) + bytes(8))
        assert sorted(amounts.values()) == [333, 333, 334]
        seen.add(max(amounts, key=lambda k: amounts[k]))
    assert seen == {A, B, C}


@pytest.mark.parametrize(
    "mode, parts, expected",
    [
        (SPLIT_AMOUNTS, {A: 900, B: 100, C: 0}, {A: 900, B: 100, C: 0}),
        (SPLIT_PERCENT, {A: 2_500, B: 7_500}, {A: 250, B: 750}),
        (SPLIT_SHARES, {A: 1, B: 3}, {A: 250, B: 750}),
        (SPLIT_SHARES, {A: 0, B: 3}, {A: 0, B: 1000}),
    ],
)
def test_modes(mode, parts, expected):
    assert _amounts(1000, mode, parts, bytes(16)) == expected


def test_every_split_adds_up():
    rng = random.Random(1)
    for _ in range(500):
        people = [bytes([i]) * 32 for i in range(rng.randint(1, 12))]
        amount = rng.randint(1, 10**6)
        shares = {p: rng.randint(0, 9) for p in people} | {people[0]: 1}
        for mode, parts in ((SPLIT_EQUAL, dict.fromkeys(people, 1)), (SPLIT_SHARES, shares)):
            result = split(amount, mode, parts, rng.randbytes(16))
            assert sum(s.amount for s in result) == amount
            assert min(s.amount for s in result) >= 0


@pytest.mark.parametrize(
    "mode, parts",
    [
        (SPLIT_EQUAL, {}),
        (SPLIT_AMOUNTS, {A: 999}),
        (SPLIT_PERCENT, {A: 9_999}),
        (SPLIT_SHARES, {A: 0}),
        (SPLIT_EQUAL, {i.to_bytes(32): 1 for i in range(101)}),
    ],
)
def test_impossible_splits(mode, parts):
    with pytest.raises(SplitError):
        split(1000, mode, parts, bytes(16))


def test_balances_follow_the_payer_not_the_author():
    anna, ben = Person("Anna"), Person("Ben")
    store = new_store(anna)
    group = store.create_group(anna.key, "Trip", "EUR")
    # Anna enters what Ben has paid
    dinner = store.create(group, anna.key, expense(ben, 1000, shares={anna.me: 400, ben.me: 600}))
    assert compute_balances(store.state(group).records()) == {ben.me: 400, anna.me: -400}
    store.create(group, anna.key, Settlement(anna.me, ben.me, 150, 1))
    assert compute_balances(store.state(group).records()) == {ben.me: 250, anna.me: -250}
    store.delete(group, anna.key, dinner.key)
    assert compute_balances(store.state(group).records()) == {ben.me: -150, anna.me: 150}


def test_suggestions_settle_everything():
    assert suggest_settlements({}) == []
    assert suggest_settlements({A: 0}) == []
    assert suggest_settlements({A: 50, B: -30, C: -20}) == [
        Transfer(B, A, 30),
        Transfer(C, A, 20),
    ]
    rng = random.Random(1)
    for _ in range(100):
        balances = {bytes([i]) * 32: rng.randint(-1000, 1000) for i in range(8)}
        balances[A] = -sum(balances.values())
        result = suggest_settlements(balances)
        assert len(result) <= 8
        for t in result:
            balances[t.debtor] += t.amount
            balances[t.creditor] -= t.amount
        assert not any(balances.values())
