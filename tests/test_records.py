# Copyright 2025 ecki
# SPDX-License-Identifier: Apache-2.0

"""What is accepted from other devices. The valid cases are in test_vectors.py."""

import random
from contextlib import suppress
from dataclasses import replace
from typing import Any

import pytest

from splitp2p.invite import Invite, InviteError
from splitp2p.messages import Hello, decode_request, encode_message
from splitp2p.records import (
    MAX_AMOUNT,
    MAX_REV,
    MEMBER_ID,
    SPLIT_EQUAL,
    SPLIT_PERCENT,
    Attachment,
    Comment,
    Member,
    Original,
    Settlement,
    Share,
    ValidationError,
    clean_file_name,
    is_line,
    sign_record,
    validate,
)
from splitp2p.wire import DecodeError, encode
from tests.helpers import Person, expense, new_store

ANNA, BEN = Person("Anna"), Person("Ben")
GROUP = b"g" * 16


def _sign(content, person=ANNA, **fields):
    values: dict[str, Any] = {"id": b"i" * 16, "rev": 1, "created_at": 1, "updated_at": 1} | fields
    return sign_record(person.key, GROUP, "EUR", content=content, **values)


GOOD = expense(ANNA, 1000)
FILE = Attachment(b"h" * 32, "bill.pdf", "application/pdf", 10)


@pytest.mark.parametrize(
    "content",
    [
        replace(GOOD, amount=0, shares=(Share(ANNA.me, 0),)),
        replace(GOOD, amount=MAX_AMOUNT + 1, shares=(Share(ANNA.me, MAX_AMOUNT + 1),)),
        replace(GOOD, shares=(Share(ANNA.me, 999),)),
        replace(GOOD, shares=()),
        replace(GOOD, shares=(Share(ANNA.me, 500), Share(ANNA.me, 500))),
        replace(GOOD, split_mode=SPLIT_EQUAL, shares=(Share(ANNA.me, 1000, 1),)),
        replace(GOOD, split_mode=SPLIT_PERCENT, shares=(Share(ANNA.me, 1000, 9_999),)),
        replace(GOOD, split_mode=9),
        replace(GOOD, title=""),
        replace(GOOD, title="x" * 121),
        replace(GOOD, title="a\nb"),
        replace(GOOD, date=-1),
        replace(GOOD, date=2_932_897),
        replace(GOOD, note="x" * 2_001),
        replace(GOOD, original=Original(5, "EUR", "1")),
        replace(GOOD, original=Original(5, "USD", "0.0")),
        replace(GOOD, original=Original(5, "USD", "1e5")),
        replace(GOOD, attachments=(FILE, FILE)),
        replace(GOOD, attachments=(replace(FILE, size=0),)),
        replace(GOOD, attachments=(replace(FILE, mime="text/html"),)),
        Settlement(ANNA.me, ANNA.me, 5, 1),
        Settlement(ANNA.me, BEN.me, 0, 1),
        Comment(ANNA.me, b"t" * 16, "", 1),
        Comment(ANNA.me, b"t" * 16, "text", 0),
        Member("Anna"),  # has an id of its own
    ],
)
def test_invalid_contents_can_not_be_signed(content):
    with pytest.raises(ValidationError):
        _sign(content)


def test_good_contents_can_be_signed():
    _sign(GOOD)
    _sign(replace(GOOD, attachments=(FILE,), original=Original(5, "USD", "0.91"), note=" a\r\nb "))
    _sign(Member(" Anna "), id=MEMBER_ID)


def test_only_the_signer_and_the_group_count():
    record = _sign(GOOD)
    assert validate(record.to_envelope(), GROUP, "EUR").content == GOOD
    with pytest.raises(ValidationError) as wrong_group:
        validate(record.to_envelope(), b"x" * 16, "EUR")
    assert wrong_group.value.is_signed
    for envelope in (
        encode({0: BEN.me, 1: record.sig, 2: record.payload}),
        encode({0: ANNA.me, 1: record.sig, 2: record.payload + b"\0"}),
        record.to_envelope()[:-1],
        record.to_envelope() + b"\0",
        b"",
    ):
        with pytest.raises(ValidationError) as unsigned:
            validate(envelope, GROUP, "EUR")
        assert not unsigned.value.is_signed


@pytest.mark.parametrize("fields", [{"rev": 0}, {"rev": MAX_REV + 1}, {"updated_at": -1}])
def test_values_out_of_range(fields):
    with pytest.raises(ValidationError):
        _sign(GOOD, **fields)


def test_member_records_can_not_be_deleted():
    with pytest.raises(ValidationError):
        _sign(None, id=MEMBER_ID, kind=1)


def test_unknown_kinds_are_kept():
    # A newer version of the app may add some; signed with our key here
    from splitp2p.crypto import sign_payload

    payload = _sign(GOOD).payload
    changed = payload.replace(b"\x02\x02", b"\x02\x18\x63", 1)  # field 2, kind 99
    if changed == payload:
        pytest.skip("the encoding has changed")
    envelope = encode({0: ANNA.me, 1: sign_payload(ANNA.key, changed), 2: changed})
    try:
        record = validate(envelope, GROUP, "EUR")
    except ValidationError as e:
        pytest.fail(str(e))
    assert record.kind == 99
    assert record.content is None
    assert not record.deleted


def test_random_changes_never_crash():
    rng = random.Random(1)
    envelope = _sign(replace(GOOD, attachments=(FILE,))).to_envelope()
    message = encode_message(Hello(b"d" * 32, ANNA.me, b"s" * 64))
    checks = ((envelope, lambda b: validate(b, GROUP, "EUR")), (message, decode_request))
    for _ in range(3_000):
        for data, read in checks:
            broken = bytearray(data)
            for _ in range(rng.randrange(1, 4)):
                broken[rng.randrange(len(broken))] = rng.randrange(256)
            with suppress(ValidationError, DecodeError):
                read(bytes(broken[: rng.randrange(1, len(broken) + 1)]))


def test_deep_nesting_does_not_exhaust_the_stack():
    with pytest.raises(DecodeError):
        decode_request(b"\x82\x18\x63" + b"\x81" * 100_000)


def test_texts():
    assert is_line("Ä 🎉", 3)
    assert not is_line(" a", 5)
    assert not is_line("a\tb", 5)
    assert not is_line("a\u2003", 5)
    assert clean_file_name(" a/b\n.pdf ") == "a/b.pdf"
    assert clean_file_name("\n") == "Attachment"


def test_damaged_invitations():
    store = new_store(ANNA)
    group = store.create_group(ANNA.key, "Trip", "EUR")
    text = store.info(group).invite().to_uri()
    assert Invite.parse(f"  {text}\n").keys.id == group
    for bad in (
        "",
        "hello",
        text[:-1],
        text + "A",
        text.replace("splitp2p", "http"),
        text[:-9] + "x" * 9,
    ):
        with pytest.raises(InviteError):
            Invite.parse(bad)
