# Copyright 2025 ecki
# SPDX-License-Identifier: Apache-2.0

"""
Storage in SQLite and merging of records.

The table `records` is the only source of synced data. Everything shown is
computed from it; expenses, payments and comments have no tables of their own.
The tables are the same as in the Rust version.

Every write compares and stores in one transaction. The state in memory follows
only after the commit, so a failure changes neither, but under the same lock, so
no thread sees the one without the other. A Store may be used from several
threads; a second process is refused.
"""

from __future__ import annotations

import contextlib
import enum
import logging
import os
import secrets
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from splitp2p.crypto import GroupKeys, generate_group_secret, public_key, sha256
from splitp2p.currency import DECIMALS
from splitp2p.invite import Invite
from splitp2p.records import (
    COMMENT,
    KINDS,
    MAX_NAME,
    MAX_REV,
    MEMBER_ID,
    Comment,
    Content,
    Expense,
    Member,
    Record,
    RecordKey,
    Settlement,
    ValidationError,
    check_signed,
    clean,
    is_line,
    sign_record,
    validate,
)
from splitp2p.state import GroupState

if TYPE_CHECKING:
    from nacl.signing import SigningKey

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
MAX_RECORDS = 50_000  # protects against overload; not part of validation

_SCHEMA = """
CREATE TABLE profile (                 -- exactly one row, never transmitted
  id INTEGER PRIMARY KEY CHECK (id = 0),
  public_key BLOB NOT NULL, name TEXT NOT NULL
) STRICT;

CREATE TABLE groups (                  -- local data, from the invitation
  group_id BLOB PRIMARY KEY, secret BLOB NOT NULL, currency TEXT NOT NULL,
  name TEXT NOT NULL, created_at INTEGER NOT NULL
) STRICT;

CREATE TABLE group_members (           -- derived from records
  group_id BLOB NOT NULL REFERENCES groups ON DELETE CASCADE,
  public_key BLOB NOT NULL, name TEXT NOT NULL,
  joined_at INTEGER NOT NULL,
  PRIMARY KEY (group_id, public_key)
) STRICT, WITHOUT ROWID;

CREATE TABLE records (                 -- all signed records as received
  group_id BLOB NOT NULL REFERENCES groups ON DELETE CASCADE,
  author BLOB NOT NULL, id BLOB NOT NULL,
  kind INTEGER NOT NULL, rev INTEGER NOT NULL, deleted INTEGER NOT NULL,
  row_hash BLOB NOT NULL, payload BLOB NOT NULL, sig BLOB NOT NULL,
  received_at INTEGER NOT NULL,
  PRIMARY KEY (group_id, author, id)
) STRICT, WITHOUT ROWID;

CREATE TABLE blobs (
  group_id BLOB NOT NULL REFERENCES groups ON DELETE CASCADE,
  hash BLOB NOT NULL, state INTEGER NOT NULL,
  PRIMARY KEY (group_id, hash)
) STRICT, WITHOUT ROWID;

CREATE TABLE rates (
  base TEXT NOT NULL, quote TEXT NOT NULL, rate TEXT NOT NULL,
  fetched_at INTEGER NOT NULL, PRIMARY KEY (base, quote)
) STRICT;

CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL) STRICT;
"""


class StoreError(Exception):
    """The message is meant for the user."""


class ForeignDatabaseError(StoreError):
    """Not a database of this version, for example one of the old format."""


class AlreadyRunningError(StoreError):
    pass


class Outcome(enum.Enum):
    """What became of a received record."""

    NEW = enum.auto()
    REPLACED = enum.auto()
    REPLACED_OWN = enum.auto()  # an own record with other content was displaced
    KNOWN = enum.auto()
    STALE = enum.auto()
    REJECTED = enum.auto()
    GROUP_FULL = enum.auto()  # valid, but there is no room for it

    @property
    def is_new(self) -> bool:
        return self in (Outcome.NEW, Outcome.REPLACED, Outcome.REPLACED_OWN)


@dataclass(frozen=True)
class GroupInfo:
    keys: GroupKeys
    name: str  # only local; other members may use another name
    created_at: int

    @property
    def id(self) -> bytes:
        return self.keys.id

    @property
    def currency(self) -> str:
        return self.keys.currency

    def invite(self) -> Invite:
        return Invite.new(self.keys.secret, self.currency, self.name)


@dataclass
class _Group:
    info: GroupInfo
    state: GroupState


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def _row_hash(author: bytes, id_: bytes, sig: bytes, payload: bytes) -> bytes:
    """Shows damage to the columns that the payload does not cover."""
    return sha256(author, id_, sig, payload)


def _lock(path: Path) -> Any:
    """
    Held as long as the app runs. Two instances with the same keys would look
    like one device in two places.
    """
    file = path.with_name(path.name + ".lock").open("a")
    try:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)  # type: ignore[attr-defined]
        else:
            import fcntl

            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
        file.close()
        raise AlreadyRunningError("SplitP2P is already running with this database.") from e
    return file


def _make_private(path: Path) -> None:
    """The database holds the group secrets: only its owner may read it."""
    if os.name != "posix":
        return
    os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
    for suffix in ("", "-wal", "-shm"):
        with contextlib.suppress(FileNotFoundError):
            path.with_name(path.name + suffix).chmod(0o600)


def _check_version(db: sqlite3.Connection) -> int:
    """Returns 0 for an empty database."""
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if not 0 <= version <= SCHEMA_VERSION:
        raise StoreError("The database was written by a newer version of the app. Please update.")
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")}
    if tables and (version == 0 or "records" not in tables):
        raise ForeignDatabaseError("The file is not a database of this version of SplitP2P.")
    return version


class Store:
    """
    All functions on records need a group id, so data of one group can't end up
    in another one.
    """

    def __init__(self, path: str | Path = ":memory:") -> None:
        self.lock = threading.RLock()
        self.max_records = MAX_RECORDS
        self._lock_file = None
        if str(path) != ":memory:":
            path = Path(path)
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists() and path.stat().st_size:
                # Look first without the right to change anything
                probe = sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True)
                with contextlib.closing(probe):
                    try:
                        _check_version(probe)
                    except sqlite3.DatabaseError as e:
                        raise ForeignDatabaseError(f"Cannot read {path}: {e}") from e
            self._lock_file = _lock(path)
            _make_private(path)
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA busy_timeout = 5000")
        self._db.execute("PRAGMA journal_mode = WAL")
        self._db.execute("PRAGMA secure_delete = ON")
        self._db.execute("PRAGMA foreign_keys = ON")
        self._profile: tuple[bytes, str] | None = None
        self._groups: dict[bytes, _Group] = {}
        self._dropped_files: set[bytes] = set()  # hashes that some record no longer names
        with self._transaction():
            if _check_version(self._db) == 0:
                for statement in _SCHEMA.split(";"):
                    self._db.execute(statement)
                self._db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            self._load()

    def close(self) -> None:
        with self.lock:
            self._db.close()
            if self._lock_file:
                self._lock_file.close()

    @contextlib.contextmanager
    def _transaction(self) -> Iterator[list[Callable[[], None]]]:
        """Yields a list for the changes in memory that follow the commit."""
        with self.lock:
            after_commit: list[Callable[[], None]] = []
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield after_commit
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            for change in after_commit:
                change()

    # ------------------------------------------------------------------
    # Loading
    # ------------------------------------------------------------------

    def _load(self) -> None:
        row = self._db.execute("SELECT public_key, name FROM profile").fetchone()
        self._profile = tuple(row) if row else None
        for row in self._db.execute(
            "SELECT group_id, secret, currency, name, created_at FROM groups"
        ).fetchall():
            group = self._load_group(*row)
            if group:
                self._groups[group.info.id] = group
            else:
                logger.error("A stored group is damaged; join it again to repair it")

    def _load_group(
        self, group_id: bytes, secret: bytes, currency: str, name: str, created_at: int
    ) -> _Group | None:
        try:
            info = GroupInfo(GroupKeys(secret, currency), name, created_at)
        except ValueError:
            return None
        if info.id != group_id:
            return None
        state = GroupState()
        rows = self._db.execute(
            "SELECT author, id, kind, rev, deleted, row_hash, payload, sig"
            " FROM records WHERE group_id = ?",
            (group_id,),
        )
        for author, id_, kind, rev, deleted, row_hash, payload, sig in rows:
            # The signature was checked on receipt. The row hash shows whether
            # it is still the same.
            record = None
            if _row_hash(author, id_, sig, payload) == row_hash:
                with contextlib.suppress(ValidationError):
                    record = check_signed(author, sig, payload, group_id, currency)
            if record and (record.id, record.kind, record.rev, int(record.deleted)) == (
                id_,
                kind,
                rev,
                deleted,
            ):
                state.insert(record)
            else:
                logger.warning("A stored record is damaged")
                key_ok = len(author) == 32 and len(id_) == 16
                state.insert_damaged((author, id_) if key_ok else None, rev)
        members = {
            key: (member, joined)
            for key, member, joined in self._db.execute(
                "SELECT public_key, name, joined_at FROM group_members WHERE group_id = ?",
                (group_id,),
            )
        }
        if members != state.members():
            self._db.execute("DELETE FROM group_members WHERE group_id = ?", (group_id,))
            for record in state.records():
                self._write_member(record)
        return _Group(info, state)

    # ------------------------------------------------------------------
    # Merging
    # ------------------------------------------------------------------

    def _group(self, group_id: bytes) -> _Group:
        try:
            return self._groups[group_id]
        except KeyError:
            raise StoreError("Unknown group.") from None

    def _merge(
        self, group: _Group, staged: dict[RecordKey, Record], record: Record, added: int = 0
    ) -> Outcome:
        """
        Writes the record if it wins. The larger pair of revision and payload
        hash wins; clocks, order of arrival and the sender do not matter.
        `staged` and `added` are changes and new rows of this transaction.
        """
        current = staged.get(record.key) or group.state.get(record.key)
        if current:
            if record.version == current.version:
                return Outcome.KNOWN
            if record.rev == current.rev:
                logger.warning(
                    "Two versions with the same revision; is the same identity used twice?"
                )
            if record.version < current.version:
                return Outcome.STALE
            own = self._profile and self._profile[0] == record.author
            displaced = own and not record.same_content(current)
            outcome = Outcome.REPLACED_OWN if displaced else Outcome.REPLACED
        elif record.key in group.state.damaged:
            outcome = Outcome.REPLACED  # any valid version is better
        else:
            if group.state.rows + added >= self.max_records:
                return Outcome.GROUP_FULL
            outcome = Outcome.NEW
        self._write(record)
        staged[record.key] = record
        if current and isinstance(current.content, Expense):
            self._dropped_files |= {a.hash for a in current.content.attachments}
        return outcome

    def _write(self, record: Record) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO records (group_id, author, id, kind, rev, deleted,"
            " row_hash, payload, sig, received_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                record.group,
                record.author,
                record.id,
                record.kind,
                record.rev,
                int(record.deleted),
                _row_hash(record.author, record.id, record.sig, record.payload),
                record.payload,
                record.sig,
                now_ms(),
            ),
        )
        self._write_member(record)

    def _write_member(self, record: Record) -> None:
        if isinstance(record.content, Member):
            self._db.execute(
                "INSERT OR REPLACE INTO group_members (group_id, public_key, name, joined_at)"
                " VALUES (?, ?, ?, ?)",
                (record.group, record.author, record.content.name, record.created_at),
            )

    def receive(
        self, group_id: bytes, envelopes: Iterable[bytes]
    ) -> list[tuple[Outcome, Record | ValidationError]]:
        """Checks and merges encoded envelopes; one result per envelope."""
        info = self.info(group_id)
        # Checking signatures takes longest and needs no lock
        checked: list[Record | ValidationError] = []
        for envelope in envelopes:
            try:
                checked.append(validate(envelope, info.id, info.currency))
            except ValidationError as e:
                checked.append(e)
        staged: dict[RecordKey, Record] = {}
        results = []
        added = 0
        with self._transaction() as after_commit:
            group = self._group(group_id)
            for item in checked:
                outcome = Outcome.REJECTED
                if isinstance(item, Record):
                    outcome = self._merge(group, staged, item, added)
                    added += outcome is Outcome.NEW
                results.append((outcome, item))
            after_commit += [partial(group.state.insert, record) for record in staged.values()]
        return results

    def wants(self, group_id: bytes, key: RecordKey, rev: int, hash8: bytes) -> bool:
        """
        Whether this version should be requested from another device. In a full
        group only changes to known records are.
        """
        with self.lock:
            state = self._group(group_id).state
            if record := state.get(key):
                return (rev, hash8) > (record.rev, record.payload_hash[:8])
            return key in state.damaged or state.rows < self.max_records

    # ------------------------------------------------------------------
    # Own records
    # ------------------------------------------------------------------

    def _write_own(
        self,
        group: _Group,
        key: SigningKey,
        id_: bytes,
        old: Record | None,
        content: Content | None,
        rev: int = 1,
    ) -> Record:
        """Signs and stores; must run inside a transaction. The caller has the
        result inserted into the state after the commit."""
        if not self.can_sign(key):
            raise StoreError("The signing key does not belong to this profile.")
        now = now_ms()
        if old and old.rev >= MAX_REV:
            raise StoreError("This entry can't be changed any more.")
        record = sign_record(
            key,
            group.info.id,
            group.info.currency,
            id=id_,
            rev=old.rev + 1 if old else rev,
            created_at=old.created_at if old else now,
            updated_at=now,
            content=content,
            kind=old.kind if old else 0,
        )
        if self._merge(group, {}, record) is Outcome.GROUP_FULL:
            raise StoreError(f"The group is full: it can hold {self.max_records} entries.")
        return record

    def create(
        self,
        group_id: bytes,
        key: SigningKey,
        content: Expense | Settlement,
        record_id: bytes | None = None,
    ) -> Record:
        """
        The id can be chosen beforehand, because it decides who pays spare
        cents of a split.
        """
        id_ = record_id or secrets.token_bytes(16)
        with self._transaction() as after_commit:
            group = self._group(group_id)
            if group.state.get((public_key(key), id_)):
                raise StoreError("There already is an entry with this id.")
            record = self._write_own(group, key, id_, None, content)
            after_commit.append(partial(group.state.insert, record))
        return record

    def add_comment(self, group_id: bytes, key: SigningKey, target: RecordKey, text: str) -> Record:
        with self._transaction() as after_commit:
            group = self._group(group_id)
            comment = Comment(*target, text, group.state.next_comment_order(target))
            record = self._write_own(group, key, secrets.token_bytes(16), None, comment)
            after_commit.append(partial(group.state.insert, record))
        return record

    def _change(
        self,
        group_id: bytes,
        key: SigningKey,
        record_key: RecordKey,
        new_content: Callable[[Record], Content | None],
    ) -> Record:
        with self._transaction() as after_commit:
            group = self._group(group_id)
            if record_key[0] != public_key(key):
                raise StoreError("Only the person who created an entry can change it.")
            old = group.state.get(record_key)
            if old is None or old.deleted:
                raise StoreError("This entry has been deleted.")
            content = new_content(old)
            if content is not None and KINDS[type(content)] != old.kind:
                raise StoreError("An entry can't change its kind.")
            record = self._write_own(group, key, old.id, old, content)
            after_commit.append(partial(group.state.insert, record))
        return record

    def change(
        self,
        group_id: bytes,
        key: SigningKey,
        record_key: RecordKey,
        content: Expense | Settlement,
    ) -> Record:
        return self._change(group_id, key, record_key, lambda old: content)

    def change_comment(
        self, group_id: bytes, key: SigningKey, record_key: RecordKey, text: str
    ) -> Record:
        def changed(old: Record) -> Content:
            if old.kind != COMMENT:
                raise StoreError("This is not a comment.")
            assert isinstance(old.content, Comment)
            return replace(old.content, text=text)

        return self._change(group_id, key, record_key, changed)

    def delete(self, group_id: bytes, key: SigningKey, record_key: RecordKey) -> Record:
        """The entry stays as an empty, deleted one, so that others learn of it."""
        return self._change(group_id, key, record_key, lambda old: None)

    def _own_member_record(self, group: _Group, key: SigningKey, name: str) -> Record:
        record_key = (public_key(key), MEMBER_ID)
        old = group.state.get(record_key)
        # A damaged record still hints at the revision others may know
        rev = min(max(group.state.damaged.get(record_key, 0), 0) + 1, MAX_REV)
        return self._write_own(group, key, MEMBER_ID, old, Member(name), rev)

    def rename_member(self, group_id: bytes, key: SigningKey, name: str) -> Record:
        """Changes the own name in this group only."""
        with self._transaction() as after_commit:
            group = self._group(group_id)
            record = self._own_member_record(group, key, name)
            after_commit.append(partial(group.state.insert, record))
        return record

    # ------------------------------------------------------------------
    # Profile
    # ------------------------------------------------------------------

    @property
    def profile(self) -> tuple[bytes, str] | None:
        """Public key and name of the person using this device."""
        return self._profile

    def can_sign(self, key: SigningKey) -> bool:
        return self._profile is not None and self._profile[0] == public_key(key)

    def set_profile(self, key: SigningKey, name: str) -> None:
        """
        The name is used for groups joined later; existing ones keep theirs
        until rename_member() is called.
        """
        name = clean(name)
        if not is_line(name, MAX_NAME):
            raise StoreError(f"The name must have 1 to {MAX_NAME} characters.")
        with self.lock:
            with self._transaction():
                self._db.execute(
                    "INSERT OR REPLACE INTO profile (id, public_key, name) VALUES (0, ?, ?)",
                    (public_key(key), name),
                )
            self._profile = (public_key(key), name)

    # ------------------------------------------------------------------
    # Groups
    # ------------------------------------------------------------------

    def groups(self) -> list[GroupInfo]:
        """Sorted by name. The only function on groups without a group id."""
        with self.lock:
            infos = [g.info for g in self._groups.values()]
        return sorted(infos, key=lambda i: (i.name.lower(), i.id))

    def has_group(self, group_id: bytes) -> bool:
        return group_id in self._groups

    def info(self, group_id: bytes) -> GroupInfo:
        with self.lock:
            return self._group(group_id).info

    def state(self, group_id: bytes) -> GroupState:
        """Hold `lock` while reading it if other threads may write."""
        return self._group(group_id).state

    def create_group(self, key: SigningKey, name: str, currency: str) -> bytes:
        return self.join(key, Invite.new(generate_group_secret(), currency, name))

    def join(self, key: SigningKey, invite: Invite) -> bytes:
        """
        Adds the group and the own member record in one transaction. A known
        group is left as it is. Returns the group id.
        """
        if invite.currency not in DECIMALS:
            raise StoreError(
                f"This version does not know the currency {invite.currency}. Please update the app."
            )
        group_id = invite.keys.id
        with self.lock:
            if self.has_group(group_id):
                return group_id
            if self._profile is None:
                raise StoreError("Please enter your name first.")
            with self._transaction():
                now = now_ms()
                # A conflict means that the row is damaged: repair it
                self._db.execute(
                    "INSERT INTO groups (group_id, secret, currency, name, created_at)"
                    " VALUES (?, ?, ?, ?, ?) ON CONFLICT DO UPDATE"
                    " SET secret = excluded.secret, currency = excluded.currency",
                    (group_id, invite.secret, invite.currency, invite.name, now),
                )
                group = self._load_group(group_id, invite.secret, invite.currency, invite.name, now)
                assert group is not None
                if not group.state.get((public_key(key), MEMBER_ID)):
                    group.state.insert(self._own_member_record(group, key, self._profile[1]))
            self._groups[group_id] = group
        return group_id

    def _unused(self, hashes: set[bytes]) -> set[bytes]:
        for group in self._groups.values() if hashes else ():
            hashes = hashes - group.state.attachments().keys()
        return hashes

    def take_unused_files(self) -> set[bytes]:
        """Files that were removed from their expense and no group needs any more."""
        with self.lock:
            dropped, self._dropped_files = self._dropped_files, set()
            return self._unused(dropped)

    def rename_group(self, group_id: bytes, name: str) -> None:
        """Only local, other members do not see this name."""
        with self.lock:
            group = self._group(group_id)
            info = group.info
            name = Invite.new(info.keys.secret, info.currency, name).name  # same rules
            with self._transaction():
                self._db.execute("UPDATE groups SET name = ? WHERE group_id = ?", (name, group_id))
            group.info = replace(info, name=name)

    def delete_group(self, group_id: bytes) -> set[bytes]:
        """
        Forgets the group on this device; others do not notice. Returns the
        hashes of files that no group needs any more.
        """
        with self.lock:
            with self._transaction():
                unused = set(self._group(group_id).state.attachments())
                self._db.execute("DELETE FROM groups WHERE group_id = ?", (group_id,))
            del self._groups[group_id]
            unused = self._unused(unused)
            # secure_delete has zeroed the pages; the log still has old ones
            self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        return unused

    # ------------------------------------------------------------------
    # Settings and exchange rates
    # ------------------------------------------------------------------

    def setting(self, key: str) -> str | None:
        with self.lock:
            row = self._db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def set_setting(self, key: str, value: str) -> None:
        with self._transaction():
            self._db.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (key, value))

    def rates(self, base: str) -> tuple[dict[str, str], int | None]:
        """Units per one unit of `base`, and when they were fetched (seconds)."""
        with self.lock:
            rows = self._db.execute(
                "SELECT quote, rate, fetched_at FROM rates WHERE base = ?", (base,)
            ).fetchall()
        return {q: r for q, r, _ in rows}, min((f for *_, f in rows), default=None)

    def save_rates(self, base: str, rates: dict[str, str], fetched_at: int) -> None:
        with self._transaction():
            self._db.execute("DELETE FROM rates WHERE base = ?", (base,))
            self._db.executemany(
                "INSERT INTO rates VALUES (?, ?, ?, ?)",
                [(base, quote, rate, fetched_at) for quote, rate in rates.items()],
            )
