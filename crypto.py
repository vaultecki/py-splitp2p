# Copyright [2025] [ecki]
# SPDX-License-Identifier: Apache-2.0

"""
Keys, signatures and message encryption.

Two independent secrets:
  - The identity key (Ed25519) of a person signs their records. Its public
    part is the member's id.
  - The group secret (32 random bytes) is shared by invitation. Everything else
    about a group is derived from it: its id, the key for messages and the key
    under which its devices meet in the public DHT.

What a signature or encryption is meant for is always part of the input, so
nothing can be reused in another place.
"""

import hashlib
import hmac
import logging
from dataclasses import dataclass, field
from pathlib import Path

import nacl.bindings
import nacl.exceptions
import nacl.signing
import nacl.utils

logger = logging.getLogger(__name__)

HKDF_SALT = b"splitp2p/2"
RECORD_CONTEXT = b"splitp2p/record/2\0"
PEER_CONTEXT = b"splitp2p/peer/2\0"
MESSAGE_CONTEXT = b"splitp2p/msg/2\0"
NONCE_LEN = 24


class CryptoError(Exception):
    """A message or signature that does not fit."""


# ---------------------------------------------------------------------------
# Identity
# ---------------------------------------------------------------------------


def generate_private_key() -> nacl.signing.SigningKey:
    return nacl.signing.SigningKey.generate()


def private_key_to_bytes(key: nacl.signing.SigningKey) -> bytes:
    return bytes(key)


def private_key_from_bytes(raw: bytes) -> nacl.signing.SigningKey:
    return nacl.signing.SigningKey(raw)


def public_key(key: nacl.signing.SigningKey) -> bytes:
    return bytes(key.verify_key)


def _verify(author: bytes, message: bytes, sig: bytes) -> bool:
    # libsodium refuses the same special cases (keys of small order and so on)
    # as the Rust version. OpenSSL doesn't, so don't swap the library.
    try:
        nacl.bindings.crypto_sign_open(sig + message, author)
    except (nacl.exceptions.BadSignatureError, nacl.exceptions.ValueError):
        return False
    return True


def sign_payload(key: nacl.signing.SigningKey, payload: bytes) -> bytes:
    return key.sign(RECORD_CONTEXT + payload).signature


def verify_payload(author: bytes, payload: bytes, sig: bytes) -> bool:
    return _verify(author, RECORD_CONTEXT + payload, sig)


def sign_member_proof(key: nacl.signing.SigningKey, group_id: bytes, peer_id: bytes) -> bytes:
    """Shows which member is behind a device."""
    return key.sign(PEER_CONTEXT + group_id + peer_id).signature


def verify_member_proof(member: bytes, sig: bytes, group_id: bytes, peer_id: bytes) -> bool:
    return _verify(member, PEER_CONTEXT + group_id + peer_id, sig)


# ---------------------------------------------------------------------------
# Group
# ---------------------------------------------------------------------------


def generate_group_secret() -> bytes:
    return nacl.utils.random(32)


def _expand(prk: bytes, info: bytes, length: int) -> bytes:
    """HKDF-Expand (RFC 5869); one block is enough for all our keys."""
    return hmac.new(prk, info + b"\x01", hashlib.sha256).digest()[:length]


@dataclass(frozen=True)
class GroupKeys:
    """
    All keys of a group. The currency is part of the derivation: the same
    secret with another currency is another group, so nobody can misread amounts.
    """

    secret: bytes = field(repr=False)
    currency: str
    id: bytes = field(init=False)
    message_key: bytes = field(init=False, repr=False)
    _prk: bytes = field(init=False, repr=False)

    def __post_init__(self) -> None:
        if len(self.secret) != 32:
            raise ValueError("the group secret must have 32 bytes")
        prk = hmac.new(HKDF_SALT, self.secret + self.currency.encode(), hashlib.sha256).digest()
        object.__setattr__(self, "_prk", prk)
        object.__setattr__(self, "id", _expand(prk, b"group-id", 16))
        object.__setattr__(self, "message_key", _expand(prk, b"message-key", 32))

    def dht_multihash(self, day: int) -> bytes:
        """Key of the entry in the public DHT; `day` counts UTC days since 1970."""
        return b"\x12\x20" + _expand(self._prk, b"dht" + day.to_bytes(4), 32)

    def seal(
        self, sender: bytes, receiver: bytes, plaintext: bytes, request_nonce: bytes | None = None
    ) -> bytes:
        """
        Encrypts a message for exactly this sender and receiver. A response is
        also bound to its request by the nonce (first 24 bytes) of the latter.
        """
        nonce = nacl.utils.random(NONCE_LEN)
        aad = _message_aad(sender, receiver, request_nonce)
        return nonce + nacl.bindings.crypto_aead_xchacha20poly1305_ietf_encrypt(
            plaintext, aad, nonce, self.message_key
        )

    def open(
        self, sender: bytes, receiver: bytes, sealed: bytes, request_nonce: bytes | None = None
    ) -> bytes:
        """Raises CryptoError alike for a foreign group, a wrong context and changed bytes."""
        aad = _message_aad(sender, receiver, request_nonce)
        try:
            return nacl.bindings.crypto_aead_xchacha20poly1305_ietf_decrypt(
                sealed[NONCE_LEN:], aad, sealed[:NONCE_LEN], self.message_key
            )
        except (nacl.exceptions.CryptoError, nacl.exceptions.TypeError, ValueError) as e:
            raise CryptoError("the message does not belong to this group, peer or request") from e


def _message_aad(sender: bytes, receiver: bytes, request_nonce: bytes | None) -> bytes:
    peers = b"".join(len(p).to_bytes(2) + p for p in (sender, receiver))
    direction = b"\0" if request_nonce is None else b"\1" + request_nonce
    return MESSAGE_CONTEXT + peers + direction


# ---------------------------------------------------------------------------
# Hashes
# ---------------------------------------------------------------------------


def sha256(*parts: bytes) -> bytes:
    h = hashlib.sha256()
    for part in parts:
        h.update(part)
    return h.digest()


def hash_file(path: Path) -> bytes:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").digest()
