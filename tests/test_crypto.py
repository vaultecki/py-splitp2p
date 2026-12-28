# Copyright 2025 ecki
# SPDX-License-Identifier: Apache-2.0

import pytest

from splitp2p import crypto
from splitp2p.crypto import CryptoError, GroupKeys


def test_private_key_round_trip():
    key = crypto.generate_private_key()
    restored = crypto.private_key_from_bytes(crypto.private_key_to_bytes(key))
    assert crypto.public_key(restored) == crypto.public_key(key)


def test_signatures_cover_payload_and_author():
    key, other = crypto.generate_private_key(), crypto.generate_private_key()
    sig = crypto.sign_payload(key, b"payload")
    assert crypto.verify_payload(crypto.public_key(key), b"payload", sig)
    assert not crypto.verify_payload(crypto.public_key(key), b"payloaD", sig)
    assert not crypto.verify_payload(crypto.public_key(other), b"payload", sig)
    assert not crypto.verify_payload(crypto.public_key(key), b"payload", sig[:-1])
    # A signed payload can't be passed off as proof of membership or vice versa
    proof = crypto.sign_member_proof(key, b"g" * 16, b"peer")
    assert crypto.verify_member_proof(crypto.public_key(key), proof, b"g" * 16, b"peer")
    assert not crypto.verify_member_proof(crypto.public_key(key), proof, b"g" * 16, b"other")
    assert not crypto.verify_payload(crypto.public_key(key), b"g" * 16 + b"peer", proof)


def test_keys_of_small_order_are_refused():
    # The neutral element "signs" everything for libraries that allow it
    neutral = b"\x01" + bytes(31)
    assert not crypto.verify_payload(neutral, b"payload", neutral + bytes(32))


def test_group_keys_depend_on_secret_and_currency():
    keys = GroupKeys(b"s" * 32, "EUR")
    assert keys.id != GroupKeys(b"s" * 32, "USD").id
    assert keys.message_key != GroupKeys(b"t" * 32, "EUR").message_key
    assert keys.dht_multihash(1)[:2] == b"\x12\x20"
    assert keys.dht_multihash(1) != keys.dht_multihash(2)
    assert "ssss" not in repr(keys)
    with pytest.raises(ValueError):
        GroupKeys(b"short", "EUR")


def test_messages_are_bound_to_peers_direction_and_request():
    keys = GroupKeys(b"s" * 32, "EUR")
    request = keys.seal(b"a", b"b", b"hello")
    assert keys.open(b"a", b"b", request) == b"hello"
    response = keys.seal(b"b", b"a", b"hi", request[:24])
    assert keys.open(b"b", b"a", response, request[:24]) == b"hi"
    for args in (
        (b"b", b"a", request),
        (b"a", b"c", request),
        (b"a", b"b", request, request[:24]),
        (b"a", b"b", request[:-1]),
        (b"a", b"b", b""),
        (b"b", b"a", response, bytes(24)),
        (b"b", b"a", response),
    ):
        with pytest.raises(CryptoError):
            keys.open(*args)
    with pytest.raises(CryptoError):
        GroupKeys(b"t" * 32, "EUR").open(b"a", b"b", request)


def test_hash_file_matches_sha256(tmp_path):
    path = tmp_path / "f"
    path.write_bytes(b"x" * 100_000)
    assert crypto.hash_file(path) == crypto.sha256(b"x" * 60_000, b"x" * 40_000)
