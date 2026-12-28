# Copyright 2025 ecki
# SPDX-License-Identifier: Apache-2.0

"""
Messages of the sync protocol, as CBOR [number, {fields}].

They travel encrypted, see crypto.GroupKeys.seal(). Records are embedded as
byte strings, so a bad one doesn't make the whole message unreadable.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from splitp2p.records import RecordKey
from splitp2p.wire import DecodeError, Reader, decode, encode

MAX_BLOB_PIECE = 256 * 1024
Entry = tuple[bytes, int, bytes]  # id, revision, first 8 bytes of the payload hash


@dataclass(frozen=True)
class Hello:
    """Request and response. The proof names the member behind the device."""

    digest: bytes
    member: bytes | None = None
    sig: bytes | None = None


@dataclass(frozen=True)
class GetSummary:
    after: RecordKey | None = None


@dataclass(frozen=True)
class Summary:
    authors: list[tuple[bytes, list[Entry]]]  # sorted by author and id
    more: bool


@dataclass(frozen=True)
class GetRecords:
    keys: list[tuple[bytes, list[bytes]]]


@dataclass(frozen=True)
class Records:
    envelopes: list[bytes]


@dataclass(frozen=True)
class PushRecords:
    envelopes: list[bytes]


@dataclass(frozen=True)
class PushAck:
    accepted: int
    known: int
    rejected: int


@dataclass(frozen=True)
class GetBlob:
    hash: bytes
    offset: int


@dataclass(frozen=True)
class Blob:
    total: int
    data: bytes


@dataclass(frozen=True)
class NotFound:
    pass


Request = Hello | GetSummary | GetRecords | PushRecords | GetBlob
Response = Hello | Summary | Records | PushAck | Blob | NotFound


def encode_message(m: Request | Response) -> bytes:
    match m:
        case Hello():
            proof = {0: m.member, 1: m.sig} if m.member else None
            return encode([0, {0: proof, 1: m.digest}])
        case GetSummary():
            return encode([1, {0: m.after}])
        case Summary():
            return encode([1, {0: m.authors, 1: m.more}])
        case GetRecords():
            return encode([2, {0: m.keys}])
        case Records():
            return encode([2, {0: m.envelopes}])
        case PushRecords():
            return encode([3, {0: m.envelopes}])
        case PushAck():
            return encode([3, {0: m.accepted, 1: m.known, 2: m.rejected}])
        case GetBlob():
            return encode([4, {0: m.hash, 1: m.offset}])
        case Blob():
            return encode([4, {0: m.total, 1: m.data}])
        case NotFound():
            return encode([5, {}])


def _hello(r: Reader) -> Hello:
    def proof() -> dict:
        return r.fields({0: lambda: r.blob(32), 1: lambda: r.blob(64)})

    f = r.fields({1: lambda: r.blob(32)}, {0: proof})
    member, sig = (f[0][0], f[0][1]) if f[0] else (None, None)
    return Hello(f[1], member, sig)


def _get_summary(r: Reader) -> GetSummary:
    key = r.fields({}, {0: lambda: r.tuple_of(lambda: r.blob(32), lambda: r.blob(16))})[0]
    return GetSummary(key)


def _summary(r: Reader) -> Summary:
    def entry() -> tuple:
        return r.tuple_of(lambda: r.blob(16), lambda: r.uint(64), lambda: r.blob(8))

    def author() -> tuple:
        return r.tuple_of(lambda: r.blob(32), lambda: r.array(entry))

    f = r.fields({0: lambda: r.array(author), 1: r.boolean})
    return Summary(f[0], f[1])


def _get_records(r: Reader) -> GetRecords:
    def author() -> tuple:
        return r.tuple_of(lambda: r.blob(32), lambda: r.array(lambda: r.blob(16)))

    return GetRecords(r.fields({0: lambda: r.array(author)})[0])


def _envelopes(r: Reader) -> list[bytes]:
    return r.fields({0: lambda: r.array(r.blob)})[0]


def _push_ack(r: Reader) -> PushAck:
    f = r.fields(dict.fromkeys(range(3), lambda: r.uint(32)))
    return PushAck(f[0], f[1], f[2])


def _get_blob(r: Reader) -> GetBlob:
    f = r.fields({0: lambda: r.blob(32), 1: lambda: r.uint(32)})
    return GetBlob(f[0], f[1])


def _blob(r: Reader) -> Blob:
    f = r.fields({0: lambda: r.uint(32), 1: r.blob})
    if not 1 <= len(f[1]) <= MAX_BLOB_PIECE:
        raise DecodeError(f"a piece of a file must have 1 to {MAX_BLOB_PIECE} bytes")
    return Blob(f[0], f[1])


def _not_found(r: Reader) -> NotFound:
    r.skip()
    return NotFound()


_REQUESTS: list[Callable] = [
    _hello,
    _get_summary,
    _get_records,
    lambda r: PushRecords(_envelopes(r)),
    _get_blob,
]
_RESPONSES: list[Callable] = [
    _hello,
    _summary,
    lambda r: Records(_envelopes(r)),
    _push_ack,
    _blob,
    _not_found,
]
_ANSWERS: dict[type, tuple[type, ...]] = {
    Hello: (Hello,),
    GetSummary: (Summary,),
    GetRecords: (Records,),
    PushRecords: (PushAck,),
    GetBlob: (Blob, NotFound),
}


def _read_variant(data: bytes, readers: list[Callable[[Reader], Any]]) -> Any:
    """A message is an array of its number and its fields."""

    def read(r: Reader) -> Any:
        numbers: list[int] = []

        def fields() -> Any:
            if not 0 <= numbers[0] < len(readers):
                raise DecodeError("unknown message")
            return readers[numbers[0]](r)

        return r.tuple_of(lambda: numbers.append(r.sint(64)), fields)[1]

    return decode(data, read)


def decode_request(data: bytes) -> Request:
    return _read_variant(data, _REQUESTS)


def decode_response(data: bytes, request: Request) -> Response:
    """Reads the response and checks that it fits the request."""
    response: Response = _read_variant(data, _RESPONSES)
    if not isinstance(response, _ANSWERS[type(request)]):
        raise DecodeError("the response does not fit the request")
    return response
