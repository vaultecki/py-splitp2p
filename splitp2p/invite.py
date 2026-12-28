# Copyright 2025 ecki
# SPDX-License-Identifier: Apache-2.0

"""
Invitations: splitp2p://join/<base64url(cbor || first 4 bytes of its SHA-256)>

Whoever has an invitation can read the whole group, so it must not be logged.
"""

import base64
import re
from dataclasses import dataclass, field

from splitp2p.crypto import GroupKeys, sha256
from splitp2p.records import clean, is_currency, is_line
from splitp2p.wire import DecodeError, Reader, decode, encode

PREFIX = "splitp2p://join/"
MAX_CHARS = 2_900  # fits into a QR code
MAX_NAME = 60
_CHECKSUM_LEN = 4


class InviteError(ValueError):
    """The message is meant for the user."""


@dataclass(frozen=True)
class Invite:
    secret: bytes = field(repr=False)
    currency: str
    name: str  # a suggestion; everybody can rename the group for themselves

    def __post_init__(self) -> None:
        if not is_currency(self.currency):
            raise InviteError("the invitation contains an invalid currency")
        if not is_line(self.name, MAX_NAME):
            raise InviteError(f"the group name must have 1 to {MAX_NAME} characters")

    @classmethod
    def new(cls, secret: bytes, currency: str, name: str) -> "Invite":
        return cls(secret, currency, clean(name))

    @property
    def keys(self) -> GroupKeys:
        return GroupKeys(self.secret, self.currency)

    def to_cbor(self) -> bytes:
        return encode({0: self.secret, 1: self.currency, 2: self.name})

    def to_uri(self) -> str:
        cbor = self.to_cbor()
        raw = cbor + sha256(cbor)[:_CHECKSUM_LEN]
        return PREFIX + base64.urlsafe_b64encode(raw).decode().rstrip("=")

    @classmethod
    def parse(cls, text: str) -> "Invite":
        text = text.strip()
        if len(text) > MAX_CHARS:
            raise InviteError(f"the invitation is longer than {MAX_CHARS} characters")
        encoded = text.removeprefix(PREFIX)
        if encoded == text or not re.fullmatch(r"[A-Za-z0-9_-]*", encoded):
            raise InviteError("the text is not a SplitP2P invitation")
        if len(encoded) % 4 == 1:
            raise InviteError("the invitation is damaged or incomplete")
        raw = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
        cbor, checksum = raw[:-_CHECKSUM_LEN], raw[-_CHECKSUM_LEN:]
        canonical = base64.urlsafe_b64encode(raw).decode().rstrip("=") == encoded
        if not canonical or sha256(cbor)[:_CHECKSUM_LEN] != checksum:
            raise InviteError("the invitation is damaged or incomplete")
        try:
            fields = decode(cbor, _read)
        except DecodeError as e:
            raise InviteError("the content of the invitation is malformed") from e
        return cls(fields[0], fields[1], fields[2])


def _read(r: Reader) -> dict:
    return r.fields({0: lambda: r.blob(32), 1: r.text, 2: r.text})
