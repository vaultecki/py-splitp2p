# Copyright 2025 ecki
# SPDX-License-Identifier: Apache-2.0

"""
Signed records: everything that is exchanged within a group.

A record is identified by its group, author and id. Only its author can write
it, and each change raises the revision `rev`. The signed bytes (`payload`) are
stored and passed on unchanged; encoding them again could lose fields of newer
versions and thus break the signature.

validate() is the one check for own and received records. Its result depends
only on the record and its group, never on the clock, the order of arrival or
other records. Otherwise devices would end up with different data.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from splitp2p.crypto import public_key, sha256, sign_payload, verify_payload
from splitp2p.wire import DecodeError, Reader, decode, encode

if TYPE_CHECKING:
    from nacl.signing import SigningKey

FORMAT_VERSION = 2

# Values of Record.kind. Others are kept and passed on, but not interpreted.
MEMBER, EXPENSE, SETTLEMENT, COMMENT = 1, 2, 3, 4
MEMBER_ID = bytes(16)  # the id of every member record; invalid for all other kinds

SPLIT_EQUAL, SPLIT_AMOUNTS, SPLIT_PERCENT, SPLIT_SHARES = range(4)
PERCENT_TOTAL = 10_000  # percentages are given in basis points

CATEGORIES = [
    "Other",
    "Food & Drink",
    "Transport",
    "Accommodation",
    "Activities",
    "Shopping",
    "Health",
]

MAX_PAYLOAD = 65_000
MAX_REV = (1 << 63) - 1
MAX_TIMESTAMP = 253_402_300_799_999  # ms, end of the year 9999
MAX_AMOUNT = 10**12
MAX_DATE = 2_932_896  # days, 9999-12-31
MAX_ORDER = 1_000_000
MAX_SHARES = 100
MAX_NAME = 40
MAX_TITLE = 120
MAX_NOTE = 2_000
MAX_FILE_NAME = 255
MAX_ATTACHMENTS = 5
MAX_ATTACHMENT_SIZE = 10 * 1024 * 1024
MIME_TYPES = ("image/jpeg", "image/png", "image/webp", "application/pdf")


# ---------------------------------------------------------------------------
# Texts
# ---------------------------------------------------------------------------

# White_Space of Unicode. str.strip() would also remove \x1c to \x1f.
_WHITESPACE = (
    "\t\n\v\f\r \x85\xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008"
    "\u2009\u200a\u2028\u2029\u202f\u205f\u3000"
)


def _is_control(char: str) -> bool:
    return unicodedata.category(char) == "Cc"


def is_line(text: str, limit: int) -> bool:
    """1 to `limit` characters, no control characters, no surrounding white space."""
    return is_multiline(text, limit) and "\n" not in text


def is_multiline(text: str, limit: int) -> bool:
    """Like is_line(), but line breaks are allowed inside."""
    return (
        1 <= len(text) <= limit
        and text == text.strip(_WHITESPACE)
        and not any(_is_control(c) and c != "\n" for c in text)
    )


def clean(text: str) -> str:
    """Prepares local input for signing. Received text is only checked."""
    return text.replace("\r\n", "\n").strip(_WHITESPACE)


def clean_file_name(name: str) -> str:
    """The name is for display only and never used as a path."""
    visible = "".join(c for c in name if not _is_control(c)).strip(_WHITESPACE)
    return visible[:MAX_FILE_NAME].rstrip(_WHITESPACE) or "Attachment"


def is_currency(code: str) -> bool:
    return re.fullmatch("[A-Z]{3}", code) is not None


# ---------------------------------------------------------------------------
# Contents
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Member:
    name: str


@dataclass(frozen=True)
class Share:
    who: bytes  # public key
    amount: int  # decisive for the balance
    input: int | None = None  # basis points or number of shares, as entered


@dataclass(frozen=True)
class Original:
    """What was paid in a foreign currency."""

    amount: int  # smallest unit of that currency
    currency: str
    rate: str  # group currency per one unit of foreign currency, decimal


@dataclass(frozen=True)
class Attachment:
    hash: bytes  # SHA-256 of the file
    name: str
    mime: str
    size: int


@dataclass(frozen=True)
class Expense:
    title: str
    amount: int  # smallest unit of the group currency
    payer: bytes
    date: int  # days since 1970-01-01 without a time zone
    category: int
    split_mode: int
    shares: tuple[Share, ...]
    original: Original | None = None
    attachments: tuple[Attachment, ...] = ()
    note: str | None = None


@dataclass(frozen=True)
class Settlement:
    sender: bytes
    receiver: bytes
    amount: int
    date: int
    original: Original | None = None
    note: str | None = None


@dataclass(frozen=True)
class Comment:
    target_author: bytes
    target_id: bytes
    text: str
    order: int  # position in the thread

    @property
    def target(self) -> tuple[bytes, bytes]:
        return self.target_author, self.target_id


Content = Member | Expense | Settlement | Comment
KINDS: dict[type, int] = {
    Member: MEMBER,
    Expense: EXPENSE,
    Settlement: SETTLEMENT,
    Comment: COMMENT,
}
RecordKey = tuple[bytes, bytes]  # author and id


@dataclass(frozen=True)
class Record:
    """A record that passed validate(), now or before it was stored."""

    author: bytes  # who signed it, not necessarily who paid
    sig: bytes
    payload: bytes
    payload_hash: bytes
    group: bytes
    kind: int
    id: bytes
    rev: int
    created_at: int  # ms, for display only
    updated_at: int
    deleted: bool
    body: bytes
    content: Content | None  # None if deleted or of an unknown kind

    @property
    def key(self) -> RecordKey:
        return self.author, self.id

    @property
    def version(self) -> tuple[int, bytes]:
        """Of two versions of a record the one with the larger value wins."""
        return self.rev, self.payload_hash

    def to_envelope(self) -> bytes:
        return encode({0: self.author, 1: self.sig, 2: self.payload})

    def same_content(self, other: Record) -> bool:
        return (self.kind, self.deleted, self.body) == (other.kind, other.deleted, other.body)


# ---------------------------------------------------------------------------
# Encoding of contents
# ---------------------------------------------------------------------------


def _person(key: bytes) -> list:
    return [0, [key]]  # variant 1 is reserved for participants without the app


def _original(o: Original | None) -> dict | None:
    return {0: o.amount, 1: o.currency, 2: o.rate} if o else None


def encode_content(c: Content) -> bytes:
    fields: dict[int, Any]
    match c:
        case Member():
            fields = {0: c.name}
        case Expense():
            fields = {
                0: c.title,
                1: c.amount,
                2: _person(c.payer),
                3: c.date,
                4: c.category,
                5: c.split_mode,
                6: [{0: _person(s.who), 1: s.amount, 2: s.input} for s in c.shares],
                7: _original(c.original),
                8: [{0: a.hash, 1: a.name, 2: a.mime, 3: a.size} for a in c.attachments],
                9: c.note,
            }
        case Settlement():
            fields = {
                0: _person(c.sender),
                1: _person(c.receiver),
                2: c.amount,
                3: c.date,
                4: _original(c.original),
                5: c.note,
            }
        case Comment():
            fields = {0: c.target_author, 1: c.target_id, 2: c.text, 3: c.order}
    return encode(fields)


def _u8(r: Reader):
    return lambda: r.uint(8)


def _u32(r: Reader):
    return lambda: r.uint(32)


def _u64(r: Reader):
    return lambda: r.uint(64)


def _i32(r: Reader):
    return lambda: r.sint(32)


def _read_person(r: Reader) -> bytes:
    def member() -> bytes:
        return r.positional(lambda: r.blob(32))

    def variant() -> None:
        if r.sint(64) != 0:
            raise DecodeError("unknown kind of participant")

    return r.tuple_of(variant, member)[1]


def _read_original(r: Reader) -> Original:
    return Original(*_values(r.fields({0: _u64(r), 1: r.text, 2: r.text})))


def _read_share(r: Reader) -> Share:
    return Share(*_values(r.fields({0: lambda: _read_person(r), 1: _u64(r)}, {2: _u32(r)})))


def _read_attachment(r: Reader) -> Attachment:
    return Attachment(
        *_values(r.fields({0: lambda: r.blob(32), 1: r.text, 2: r.text, 3: _u32(r)})),
    )


def _values(fields: dict[int, Any]) -> list:
    return [fields[i] for i in sorted(fields)]


def _read_member(r: Reader) -> Member:
    return Member(*_values(r.fields({0: r.text})))


def _read_expense(r: Reader) -> Expense:
    values = _values(
        r.fields(
            {
                0: r.text,
                1: _u64(r),
                2: lambda: _read_person(r),
                3: _i32(r),
                4: _u8(r),
                5: _u8(r),
                6: lambda: tuple(r.array(lambda: _read_share(r))),
                8: lambda: tuple(r.array(lambda: _read_attachment(r))),
            },
            {7: lambda: _read_original(r), 9: r.text},
        )
    )
    return Expense(*values)


def _read_settlement(r: Reader) -> Settlement:
    def person() -> bytes:
        return _read_person(r)

    values = _values(
        r.fields(
            {0: person, 1: person, 2: _u64(r), 3: _i32(r)},
            {4: lambda: _read_original(r), 5: r.text},
        )
    )
    return Settlement(*values)


def _read_comment(r: Reader) -> Comment:
    return Comment(
        *_values(r.fields({0: lambda: r.blob(32), 1: lambda: r.blob(16), 2: r.text, 3: _u32(r)}))
    )


def _read_envelope(r: Reader) -> list[bytes]:
    if r.count_map() != 3:
        raise DecodeError("an envelope has exactly three fields")
    return _values(r.fields({0: lambda: r.blob(32), 1: lambda: r.blob(64), 2: r.blob}))


def _read_payload(r: Reader) -> list:
    return _values(
        r.fields(
            {
                0: _u8(r),
                1: lambda: r.blob(16),
                2: lambda: r.uint(16),
                3: lambda: r.blob(16),
                4: _u64(r),
                5: lambda: r.sint(64),
                6: r.boolean,
                7: r.blob,
                8: lambda: r.sint(64),
            }
        )
    )


def version_of(envelope: bytes) -> tuple[bytes, bytes] | None:
    """Author and payload hash of an envelope, without any check."""
    try:
        author, _, payload = decode(envelope, _read_envelope)
    except DecodeError:
        return None
    return author, sha256(payload)


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


class ValidationError(ValueError):
    """
    `is_signed`: the author really signed this version. It is then invalid no
    matter who delivers it; all other errors may be the messenger's fault.
    """

    def __init__(self, message: str, is_signed: bool = True) -> None:
        super().__init__(message)
        self.is_signed = is_signed


def _ensure(condition: bool, message: str) -> None:
    if not condition:
        raise ValidationError(message)


def validate(envelope: bytes, group: bytes, currency: str) -> Record:
    """Checks an encoded envelope. Raises ValidationError."""
    try:
        author, sig, payload = decode(envelope, _read_envelope)
    except DecodeError as e:
        raise ValidationError("the envelope is malformed", is_signed=False) from e
    if len(payload) > MAX_PAYLOAD:
        raise ValidationError("the record is too large", is_signed=False)
    # Before anything inside is looked at
    if not verify_payload(author, payload, sig):
        raise ValidationError("the signature does not match", is_signed=False)
    return check_signed(author, sig, payload, group, currency)


def check_signed(author: bytes, sig: bytes, payload: bytes, group: bytes, currency: str) -> Record:
    """Everything but the signature, which was checked just now or before storing."""
    try:
        fields = decode(payload, _read_payload)
    except DecodeError as e:
        raise ValidationError("the payload is malformed") from e
    v, record_group, kind, id_, rev, updated_at, deleted, body, created_at = fields
    _ensure(v == FORMAT_VERSION, "unsupported format version")
    _ensure(record_group == group, "the record belongs to another group")
    _ensure(1 <= rev <= MAX_REV, "the revision is out of range")
    _ensure(0 <= created_at <= MAX_TIMESTAMP, "a timestamp is out of range")
    _ensure(0 <= updated_at <= MAX_TIMESTAMP, "a timestamp is out of range")

    _ensure((id_ == MEMBER_ID) == (kind == MEMBER), "the id does not fit the kind of record")
    content = None
    if deleted:
        _ensure(kind != MEMBER, "this kind of record cannot be deleted")
        _ensure(not body, "a deleted record still has content")
    else:
        content = _check_content(kind, body, currency)
    return Record(
        author=author,
        sig=sig,
        payload=payload,
        payload_hash=sha256(payload),
        group=group,
        kind=kind,
        id=id_,
        rev=rev,
        created_at=created_at,
        updated_at=updated_at,
        deleted=deleted,
        body=body,
        content=content,
    )


_READERS = {
    MEMBER: _read_member,
    EXPENSE: _read_expense,
    SETTLEMENT: _read_settlement,
    COMMENT: _read_comment,
}


def _check_content(kind: int, body: bytes, currency: str) -> Content | None:
    read = _READERS.get(kind)
    if read is None:
        return None
    try:
        content: Content = decode(body, read)
    except DecodeError as e:
        raise ValidationError("the content is malformed") from e
    match content:
        case Member():
            _ensure(
                is_line(content.name, MAX_NAME), f"The name must have 1 to {MAX_NAME} characters."
            )
        case Expense():
            _check_expense(content, currency)
        case Settlement():
            _ensure(content.sender != content.receiver, "From and To must be different.")
            _check_amount_and_date(content.amount, content.date)
            _check_original(content.original, currency)
            _check_note(content.note)
        case Comment():
            _ensure(
                is_multiline(content.text, MAX_NOTE),
                f"A comment must have 1 to {MAX_NOTE} characters.",
            )
            _ensure(1 <= content.order <= MAX_ORDER, "the order is out of range")
    return content


def _check_amount_and_date(amount: int, date: int) -> None:
    _ensure(1 <= amount <= MAX_AMOUNT, "The amount is too small or too large.")
    _ensure(0 <= date <= MAX_DATE, "The date must be between 1970 and 9999.")


def _check_note(note: str | None) -> None:
    _ensure(
        note is None or is_multiline(note, MAX_NOTE), f"A note has at most {MAX_NOTE} characters."
    )


def _check_expense(e: Expense, currency: str) -> None:
    _ensure(is_line(e.title, MAX_TITLE), f"The description must have 1 to {MAX_TITLE} characters.")
    _check_amount_and_date(e.amount, e.date)
    _check_shares(e)
    _check_original(e.original, currency)
    _check_attachments(e.attachments)
    _check_note(e.note)


def _check_shares(e: Expense) -> None:
    """Whether amounts match the inputs is deliberately not checked."""
    people = {s.who for s in e.shares}
    _ensure(
        1 <= len(e.shares) <= MAX_SHARES and len(people) == len(e.shares),
        f"An expense is split between 1 and {MAX_SHARES} different people.",
    )
    _ensure(sum(s.amount for s in e.shares) == e.amount, "The shares do not add up to the amount.")
    inputs = [s.input for s in e.shares if s.input is not None]
    if e.split_mode in (SPLIT_EQUAL, SPLIT_AMOUNTS):
        _ensure(not inputs, "this kind of split has no inputs")
        return
    _ensure(e.split_mode in (SPLIT_PERCENT, SPLIT_SHARES), "unknown kind of split")
    _ensure(len(inputs) == len(e.shares), "an input is missing")
    if e.split_mode == SPLIT_PERCENT:
        _ensure(sum(inputs) == PERCENT_TOTAL, "The percentages must add up to 100.")
    else:
        _ensure(sum(inputs) > 0, "The shares must not all be zero.")


def _check_original(original: Original | None, currency: str) -> None:
    if original is None:
        return
    _ensure(1 <= original.amount <= MAX_AMOUNT, "The amount is too small or too large.")
    _ensure(
        is_currency(original.currency) and original.currency != currency,
        "invalid original currency",
    )
    _ensure(is_rate(original.rate), "The exchange rate is invalid.")


def is_rate(rate: str) -> bool:
    """A decimal number greater than zero with at most 20 characters."""
    return (
        len(rate) <= 20
        and re.fullmatch(r"[0-9]+(\.[0-9]+)?", rate) is not None
        and re.search("[1-9]", rate) is not None
    )


def _check_attachments(attachments: tuple[Attachment, ...]) -> None:
    hashes = {a.hash for a in attachments}
    _ensure(
        len(attachments) <= MAX_ATTACHMENTS and len(hashes) == len(attachments),
        f"An expense can have up to {MAX_ATTACHMENTS} different files.",
    )
    for a in attachments:
        _ensure(1 <= a.size <= MAX_ATTACHMENT_SIZE, "A file can have at most 10 MiB.")
        _ensure(is_line(a.name, MAX_FILE_NAME), "invalid file name")
        _ensure(a.mime in MIME_TYPES, "unsupported kind of file")


# ---------------------------------------------------------------------------
# Signing
# ---------------------------------------------------------------------------


def _cleaned(c: Content) -> Content:
    def note(text: str | None) -> str | None:
        return clean(text or "") or None

    match c:
        case Member():
            return Member(clean(c.name))
        case Expense():
            files = tuple(replace(a, name=clean_file_name(a.name)) for a in c.attachments)
            return replace(c, title=clean(c.title), note=note(c.note), attachments=files)
        case Settlement():
            return replace(c, note=note(c.note))
        case Comment():
            return replace(c, text=clean(c.text))


def sign_record(
    key: SigningKey,
    group: bytes,
    currency: str,
    *,
    id: bytes,
    rev: int,
    created_at: int,
    updated_at: int,
    content: Content | None = None,
    kind: int = 0,
) -> Record:
    """
    Cleans local input, signs it and applies the same checks as to received
    records. Without content the record is marked as deleted; it then needs
    `kind`.
    """
    body = b""
    if content is not None:
        content = _cleaned(content)
        kind, body = KINDS[type(content)], encode_content(content)
    payload = encode(
        {
            0: FORMAT_VERSION,
            1: group,
            2: kind,
            3: id,
            4: rev,
            5: updated_at,
            6: content is None,
            7: body,
            8: created_at,
        }
    )
    if len(payload) > MAX_PAYLOAD:
        raise ValidationError("the record is too large", is_signed=False)
    return check_signed(public_key(key), sign_payload(key, payload), payload, group, currency)
