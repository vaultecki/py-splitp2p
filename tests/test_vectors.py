# Copyright 2025 ecki
# SPDX-License-Identifier: Apache-2.0

"""The reference values of the Rust version (docs/test-vectors.json there).

Never change the file to make a test pass: it defines the format.
"""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from splitp2p import messages as m
from splitp2p.crypto import GroupKeys, private_key_from_bytes, public_key, sha256, sign_member_proof
from splitp2p.invite import Invite
from splitp2p.ledger import compute_balances, split
from splitp2p.records import (
    COMMENT,
    MEMBER_ID,
    SPLIT_EQUAL,
    SPLIT_PERCENT,
    Comment,
    Expense,
    Member,
    sign_record,
    validate,
)
from splitp2p.state import digest
from splitp2p.wire import encode

V = json.loads((Path(__file__).parent / "data" / "test-vectors.json").read_text())
h = bytes.fromhex
KEYS = {n: private_key_from_bytes(h(i["seed"])) for n, i in V["identities"].items()}
ALICE, BOB, CAROL = (public_key(KEYS[n]) for n in ("alice", "bob", "carol"))
GROUP = GroupKeys(h(V["kdf"]["secret"]), "EUR")
EXPENSE_ID = b"\x22" * 16
T1, T2 = 1_798_000_000_000, 1_798_000_060_000


def _sign(who, content=None, **kw):
    fields = {"rev": 1, "created_at": T1, "updated_at": T1, **kw}
    return sign_record(KEYS[who], GROUP.id, "EUR", content=content, **fields)


def _member():
    return _sign("alice", Member("Alice"), id=MEMBER_ID)


def _expense():
    shares = split(1000, SPLIT_EQUAL, dict.fromkeys((ALICE, BOB, CAROL), 1), EXPENSE_ID)
    # Title, date and category come from the vector, the split is computed here
    known = validate(_envelope("alice", V["expense_record"]), GROUP.id, "EUR").content
    assert isinstance(known, Expense)
    content = replace(known, amount=1000, payer=BOB, split_mode=SPLIT_EQUAL, shares=shares)
    return _sign("alice", content, id=EXPENSE_ID)


def _envelope(who, vector):
    return encode({0: public_key(KEYS[who]), 1: h(vector["signature"]), 2: h(vector["payload"])})


def test_identities():
    for name, identity in V["identities"].items():
        assert public_key(KEYS[name]).hex() == identity["public"]


def test_group_keys():
    kdf = V["kdf"]
    assert GROUP.id.hex() == kdf["group_id"]
    assert GROUP.message_key.hex() == kdf["message_key"]
    assert GroupKeys(GROUP.secret, "USD").id.hex() == kdf["group_id_if_usd"]
    assert GROUP.dht_multihash(V["dht_key"]["day"]).hex() == V["dht_key"]["multihash"]


def test_invitation():
    invite = Invite(GROUP.secret, "EUR", "Kreta")
    assert invite.to_cbor().hex() == V["invite"]["cbor"]
    assert invite.to_uri() == V["invite"]["uri"]
    assert Invite.parse(V["invite"]["uri"]) == invite


def test_member_record():
    record, vector = _member(), V["member_record"]
    assert record.body.hex() == vector["body"]
    assert record.payload.hex() == vector["payload"]
    assert record.sig.hex() == vector["signature"]
    assert record.to_envelope().hex() == vector["envelope"]


def test_expense_record():
    record, vector = _expense(), V["expense_record"]
    assert record.body.hex() == vector["body"]
    assert record.payload.hex() == vector["payload"]
    assert record.payload_hash.hex() == vector["payload_sha256"]
    assert record.sig.hex() == vector["signature"]
    names = {"alice": ALICE, "bob": BOB, "carol": CAROL}
    expected = {names[n]: b for n, b in V["balances_after_expense"].items()}
    assert compute_balances([record]) == expected


def test_deleted_expense():
    record = _sign("alice", id=EXPENSE_ID, rev=2, updated_at=T2, kind=2)
    assert record.payload.hex() == V["expense_tombstone"]["payload"]
    assert record.sig.hex() == V["expense_tombstone"]["signature"]


def test_comment():
    vector = V["comment_record_by_bob"]
    record = _sign("bob", Comment(ALICE, EXPENSE_ID, "Stimmt der Betrag?", 1), id=b"\x44" * 16)
    assert record.kind == COMMENT
    assert record.payload.hex() == vector["payload"]
    assert record.sig.hex() == vector["signature"]


@pytest.mark.parametrize(
    ("name", "amount", "mode"),
    [
        ("split_equal_1000_by_3", 1000, SPLIT_EQUAL),
        ("split_percent_999_50_30_20", 999, SPLIT_PERCENT),
    ],
)
def test_split(name, amount, mode):
    vector = V[name]
    if mode == SPLIT_EQUAL:
        parts = dict.fromkeys((CAROL, ALICE, BOB), 1)
    else:
        parts = {h(k): w for k, w in vector["weights_in_member_order"]}
    shares = split(amount, mode, parts, h(vector["record_id"]))
    assert [(s.who.hex(), s.amount) for s in shares] == [
        (s["member"], s["amount"]) for s in vector["shares"]
    ]


def test_sealed_messages(monkeypatch):
    for name in ("sealed_message", "sealed_response"):
        v = V[name]
        sender, receiver = h(v["sender_peer_id_bytes"]), h(v["receiver_peer_id_bytes"])
        request = h(v["request_nonce"]) if "request_nonce" in v else None
        assert GROUP.open(sender, receiver, h(v["sealed"]), request) == h(v["plaintext"])
        monkeypatch.setattr("nacl.utils.random", lambda n, v=v: h(v["nonce"]))
        sealed = GROUP.seal(sender, receiver, h(v["plaintext"]), request)
        assert sealed.hex() == v["sealed"]


def test_messages():
    member, expense = _member(), _expense()
    envelopes = [member.to_envelope(), expense.to_envelope()]
    both = digest([expense, member])
    assert both.hex() == V["digest"]["member_and_expense_rev1"]
    assert digest([]).hex() == V["digest"]["empty"]
    peer_id = h(V["member_proof"]["peer_id_bytes"])
    sig = sign_member_proof(KEYS["alice"], GROUP.id, peer_id)
    assert sig.hex() == V["member_proof"]["signature"]

    hello = m.Hello(both, ALICE, sig)
    file = sha256(b"hello")
    requests: dict[str, m.Request] = {
        "hello": hello,
        "hello_observer": m.Hello(digest([])),
        "get_summary_first": m.GetSummary(),
        "get_summary_after_member": m.GetSummary((ALICE, MEMBER_ID)),
        "get_records": m.GetRecords([(ALICE, [MEMBER_ID, EXPENSE_ID])]),
        "push_records": m.PushRecords(envelopes),
        "get_blob": m.GetBlob(file, 262_144),
    }
    assert requests.keys() == V["messages"]["request"].keys()
    for name, request in requests.items():
        raw = h(V["messages"]["request"][name])
        assert m.encode_message(request) == raw, name
        assert m.decode_request(raw) == request, name

    entries = [(r.id, r.rev, r.payload_hash[:8]) for r in (member, expense)]
    responses: dict[str, tuple[m.Response, m.Request]] = {
        "hello": (hello, hello),
        "summary": (m.Summary([(ALICE, entries)], False), m.GetSummary()),
        "records": (m.Records(envelopes), m.GetRecords([])),
        "push_ack_accepted2_known1_rejected0": (m.PushAck(2, 1, 0), m.PushRecords([])),
        "blob": (m.Blob(5, b"hello"), m.GetBlob(file, 0)),
        "not_found": (m.NotFound(), m.GetBlob(file, 0)),
    }
    assert responses.keys() == V["messages"]["response"].keys()
    for name, (response, request) in responses.items():
        raw = h(V["messages"]["response"][name])
        assert m.encode_message(response) == raw, name
        assert m.decode_response(raw, request) == response, name
