# Copyright [2025] [ecki]
# SPDX-License-Identifier: Apache-2.0

"""
CBOR, the encoding of everything that is signed, stored or sent.

All devices of a group must accept and refuse exactly the same bytes, or their
data drifts apart. The reader therefore follows the rules of `minicbor`, which
the Rust version uses: maps with integer keys, unknown fields are skipped, the
last one of repeated fields counts, strings must have a definite length, and
nothing may follow the value.
"""

from __future__ import annotations

import struct
from collections.abc import Callable
from typing import Any

UINT, NEGATIVE, BYTES, TEXT, ARRAY, MAP, TAG, SIMPLE = range(8)
NULL = 0xF6
BREAK = 0xFF
_INDEFINITE = 31


class DecodeError(ValueError):
    """The bytes are not what was expected."""


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------


def _head(major: int, value: int) -> bytes:
    if value < 24:
        return bytes([major << 5 | value])
    for info, fmt in ((24, ">B"), (25, ">H"), (26, ">I"), (27, ">Q")):
        if value < 1 << 8 * struct.calcsize(fmt):
            return bytes([major << 5 | info]) + struct.pack(fmt, value)
    raise ValueError("number too large")


def encode(value: Any) -> bytes:
    """
    int, bool, bytes, str, list/tuple and dict. Fields of a dict that are None
    are left out. Floats are forbidden by the format.
    """
    if isinstance(value, bool):
        return b"\xf5" if value else b"\xf4"
    if isinstance(value, int):
        return _head(UINT, value) if value >= 0 else _head(NEGATIVE, -1 - value)
    if isinstance(value, bytes):
        return _head(BYTES, len(value)) + value
    if isinstance(value, str):
        raw = value.encode()
        return _head(TEXT, len(raw)) + raw
    if isinstance(value, list | tuple):
        return _head(ARRAY, len(value)) + b"".join(map(encode, value))
    if isinstance(value, dict):
        items = [(k, v) for k, v in value.items() if v is not None]
        return _head(MAP, len(items)) + b"".join(encode(k) + encode(v) for k, v in items)
    raise TypeError(f"cannot encode {type(value).__name__}")


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


class Reader:
    """Reads one item after the other. Every method raises DecodeError."""

    def __init__(self, data: bytes) -> None:
        self._data = data
        self._pos = 0

    @property
    def at_end(self) -> bool:
        return self._pos == len(self._data)

    def peek(self) -> int:
        if self.at_end:
            raise DecodeError("unexpected end")
        return self._data[self._pos]

    def _take(self, n: int) -> bytes:
        end = self._pos + n
        if end > len(self._data):
            raise DecodeError("unexpected end")
        part = self._data[self._pos : end]
        self._pos = end
        return part

    def _argument(self, info: int) -> int:
        if info < 24:
            return info
        if info > 27:
            raise DecodeError("invalid length")
        return int.from_bytes(self._take(1 << info - 24))

    def _expect(self, major: int) -> int:
        """Reads the first byte of an item and returns its lower five bits."""
        byte = self.peek()
        if byte >> 5 != major:
            raise DecodeError(f"unexpected type {byte >> 5}, wanted {major}")
        self._pos += 1
        return byte & 31

    def uint(self, bits: int) -> int:
        value = self._argument(self._expect(UINT))
        if value >> bits:
            raise DecodeError("number too large")
        return value

    def sint(self, bits: int) -> int:
        negative = self.peek() >> 5 == NEGATIVE
        value = self._argument(self._expect(NEGATIVE if negative else UINT))
        if value >> bits - 1:
            raise DecodeError("number too large")
        return -1 - value if negative else value

    def boolean(self) -> bool:
        byte = self._take(1)[0]
        if byte not in (0xF4, 0xF5):
            raise DecodeError("expected a bool")
        return byte == 0xF5

    def blob(self, length: int | None = None) -> bytes:
        value = self._take(self._argument(self._expect(BYTES)))
        if length is not None and len(value) != length:
            raise DecodeError(f"expected {length} bytes")
        return value

    def text(self) -> str:
        return self._utf8(self._take(self._argument(self._expect(TEXT))))

    @staticmethod
    def _utf8(raw: bytes) -> str:
        try:
            return raw.decode()
        except UnicodeDecodeError as e:
            raise DecodeError("invalid text") from e

    def _length(self, major: int) -> int | None:
        """Number of entries of an array or map, None if it ends with a break."""
        info = self._expect(major)
        return None if info == _INDEFINITE else self._argument(info)

    def _entries(self, major: int):
        """Yields once per entry; the caller reads the entry."""
        length = self._length(major)
        if length is None:
            while self.peek() != BREAK:
                yield
            self._pos += 1
        else:
            for _ in range(length):
                yield

    def array(self, read: Callable[[], Any]) -> list:
        return [read() for _ in self._entries(ARRAY)]

    def tuple_of(self, *reads: Callable[[], Any]) -> tuple:
        if self._length(ARRAY) != len(reads):
            raise DecodeError(f"expected {len(reads)} values")
        return tuple(read() for read in reads)

    def nullable(self, read: Callable[[], Any]) -> Any:
        if self.peek() == NULL:
            self._pos += 1
            return None
        return read()

    def fields(self, required: dict[int, Callable], optional: dict[int, Callable] | None = None):
        """
        Reads the fields of a struct and returns {number: value}. Optional
        fields are None if missing.
        """
        optional = optional or {}
        fields: dict[int, Any] = dict.fromkeys(optional)
        for _ in self._entries(MAP):
            number = self.sint(64)
            if number in required:
                fields[number] = required[number]()
            elif number in optional:
                fields[number] = self.nullable(optional[number])
            else:
                self.skip()
        if missing := required.keys() - fields.keys():
            raise DecodeError(f"field {min(missing)} is missing")
        return fields

    def positional(self, first: Callable[[], Any]) -> Any:
        """An array of which only the first value is known."""
        values: list[Any] = []
        for _ in self._entries(ARRAY):
            if values:
                self.skip()
            else:
                values.append(first())
        if not values:
            raise DecodeError("value 0 is missing")
        return values[0]

    def count_map(self) -> int:
        """Number of entries of the map at this position; nothing is consumed."""
        start = self._pos
        length = self._length(MAP)
        if length is None:
            length = 0
            while self.peek() != BREAK:
                self.skip()
                self.skip()
                length += 1
        self._pos = start
        return length

    def _skip_chunks(self, major: int) -> None:
        info = self._expect(major)
        if info != _INDEFINITE:
            raw = self._take(self._argument(info))
            if major == TEXT:
                self._utf8(raw)
            return
        while self.peek() != BREAK:
            raw = self._take(self._argument(self._expect(major)))
            if major == TEXT:
                self._utf8(raw)
        self._pos += 1

    def skip(self) -> None:
        """
        Skips one item of any type, without recursion. The bookkeeping is that
        of minicbor, including what it tolerates in malformed input: `rounds`
        items and `breaks` ends of indefinite containers are still to come,
        `stack` holds the containers around them.
        """
        rounds, breaks = 1, 0
        stack: list[int | None] = []
        while rounds or breaks or stack:
            byte = self.peek()
            major, info = byte >> 5, byte & 31
            if byte != BREAK and info > 27 and not (info == _INDEFINITE and BYTES <= major <= MAP):
                raise DecodeError("unknown type")
            if byte == BREAK:
                self._pos += 1
                if rounds == 0 and breaks == 0:
                    if stack and stack[-1] is None:
                        stack.pop()
                else:
                    breaks = max(0, breaks - 1)
            elif major in (BYTES, TEXT):
                self._skip_chunks(major)
            elif major in (ARRAY, MAP):
                length = self._length(major)
                if length is not None:
                    length *= 2 if major == MAP else 1
                if length == 0:
                    pass
                elif rounds == 0 and breaks == 0:
                    stack.append(length)
                elif length is not None:
                    rounds += length
                elif rounds < 2:
                    breaks += 1
                else:
                    stack += [None] * breaks + [rounds - 1, None]
                    rounds = breaks = 0
            else:
                self._pos += 1
                self._argument(info)
                if major == TAG:
                    continue  # belongs to the next item

            if rounds or breaks:
                rounds = max(0, rounds - 1)
                continue
            while stack and stack[-1] == 0:
                stack.pop()
            if not stack:
                break
            if (top := stack[-1]) is not None:
                stack[-1] = top - 1


def decode(data: bytes, read: Callable[[Reader], Any]) -> Any:
    """Reads one value and refuses anything behind it."""
    reader = Reader(data)
    value = read(reader)
    if not reader.at_end:
        raise DecodeError("trailing bytes")
    return value
