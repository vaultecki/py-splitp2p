# Copyright 2025 ecki
# SPDX-License-Identifier: Apache-2.0

import sqlite3
import threading
from dataclasses import replace

import pytest

from splitp2p.crypto import generate_private_key
from splitp2p.invite import Invite
from splitp2p.records import MEMBER_ID, Attachment, Comment, Settlement
from splitp2p.storage import (
    AlreadyRunningError,
    ForeignDatabaseError,
    Outcome,
    Store,
    StoreError,
)
from tests.helpers import Person, expense, new_store


@pytest.fixture
def anna():
    return Person("Anna")


@pytest.fixture
def ben():
    return Person("Ben")


@pytest.fixture
def store(anna):
    return new_store(anna)


@pytest.fixture
def group(store, anna):
    return store.create_group(anna.key, "Trip", "EUR")


def _reopen(store, path):
    store.close()
    return Store(path)


def test_everything_survives_a_restart(anna, ben, tmp_path):
    path = tmp_path / "db" / "splitp2p.db"
    store = new_store(anna, path)
    group = store.create_group(anna.key, "Trip", "EUR")
    ben.join(store, group)
    record = store.create(group, anna.key, expense(anna))
    store.change(group, anna.key, record.key, expense(anna, 500))
    comment = store.add_comment(group, anna.key, record.key, "Hi")
    store.set_setting("port", "123")
    store.save_rates("EUR", {"USD": "1.1"}, 5)
    before = store.state(group).digest()

    store = _reopen(store, path)
    state = store.state(group)
    assert state.digest() == before
    assert {name for name, _ in state.members().values()} == {"Anna", "Ben"}
    assert state.get(record.key).content.amount == 500
    assert state.threads()[record.key][0].key == comment.key
    assert store.profile == (anna.me, "Anna")
    assert store.info(group).name == "Trip"
    assert store.setting("port") == "123"
    assert store.rates("EUR") == ({"USD": "1.1"}, 5)


def test_only_one_instance_and_private_files(anna, tmp_path):
    path = tmp_path / "splitp2p.db"
    store = new_store(anna, path)
    with pytest.raises(AlreadyRunningError):
        Store(path)
    for file in tmp_path.glob("splitp2p.db*"):
        if not file.name.endswith(".lock"):
            assert file.stat().st_mode & 0o077 == 0, file
    store = _reopen(store, path)
    store.close()


def test_database_of_the_old_version_is_left_alone(tmp_path):
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE expenses (id TEXT)")
    db.commit()
    db.close()
    before = path.read_bytes()
    with pytest.raises(ForeignDatabaseError):
        Store(path)
    assert path.read_bytes() == before
    path.write_bytes(b"not a database at all, but long enough" * 100)
    with pytest.raises(ForeignDatabaseError):
        Store(path)


def test_newer_version_wins_in_any_order(store, group, ben):
    versions = [
        ben.sign(store, group, expense(ben, title=f"v{rev}"), rev=rev).to_envelope()
        for rev in (1, 2, 3)
    ]
    for envelope, expected in (
        (versions[1], Outcome.NEW),
        (versions[0], Outcome.STALE),
        (versions[1], Outcome.KNOWN),
        (versions[2], Outcome.REPLACED),
    ):
        assert store.receive(group, [envelope])[0][0] is expected
    assert store.state(group).timeline()[0].content.title == "v3"
    # All in one message, too
    assert [o for o, _ in store.receive(group, versions)] == [
        Outcome.STALE,
        Outcome.STALE,
        Outcome.KNOWN,
    ]


def test_same_revision_is_decided_by_the_hash(anna, ben):
    results = set()
    a, b = new_store(anna), new_store(anna)
    invite = a.info(a.create_group(anna.key, "Trip", "EUR")).invite()
    group = b.join(anna.key, invite)
    one = ben.sign(a, group, expense(ben, title="one")).to_envelope()
    two = ben.sign(a, group, expense(ben, title="two")).to_envelope()
    for store, order in ((a, [one, two]), (b, [two, one])):
        for envelope in order:
            store.receive(group, [envelope])
        results.add(store.state(group).timeline()[0].content.title)  # type: ignore[union-attr]
    assert len(results) == 1


def test_deletion_is_final_for_older_versions(store, group, anna):
    record = store.create(group, anna.key, expense(anna))
    deleted = store.delete(group, anna.key, record.key)
    assert deleted.deleted
    assert deleted.rev == 2
    assert store.state(group).timeline() == []
    assert store.receive(group, [record.to_envelope()])[0][0] is Outcome.STALE
    with pytest.raises(StoreError):
        store.change(group, anna.key, record.key, expense(anna))


def test_only_own_records_and_the_same_kind_can_be_changed(store, group, anna, ben):
    theirs = ben.sign(store, group, expense(ben))
    store.receive(group, [theirs.to_envelope()])
    with pytest.raises(StoreError):
        store.change(group, anna.key, theirs.key, expense(anna))
    with pytest.raises(StoreError):
        store.delete(group, anna.key, theirs.key)
    with pytest.raises(StoreError):
        store.create(group, ben.key, expense(ben))  # not the key of the profile
    mine = store.create(group, anna.key, expense(anna))
    with pytest.raises(StoreError):
        store.change(group, anna.key, mine.key, Settlement(anna.me, ben.me, 5, 1))
    with pytest.raises(StoreError):
        store.change(group, anna.key, (anna.me, b"?" * 16), expense(anna))


def test_change_keeps_creation_time(store, group, anna):
    record = store.create(group, anna.key, expense(anna))
    changed = store.change(group, anna.key, record.key, expense(anna, 5))
    assert (changed.created_at, changed.rev) == (record.created_at, 2)


def test_invalid_input_changes_nothing(store, group, anna):
    before = store.state(group).digest()
    with pytest.raises(ValueError):
        store.create(group, anna.key, replace(expense(anna), title=""))
    assert store.state(group).digest() == before


def test_comments_have_an_order_independent_of_clocks(store, group, anna, ben):
    record = store.create(group, anna.key, expense(anna))
    first = store.add_comment(group, anna.key, record.key, "first")
    # Ben's clock is far in the past
    answer = ben.sign(store, group, Comment(anna.me, record.id, "answer", 2), created_at=1)
    store.receive(group, [answer.to_envelope()])
    last = store.add_comment(group, anna.key, record.key, "last")
    edited = store.change_comment(group, anna.key, first.key, "first, edited")
    assert edited.content.order == 1
    thread = store.state(group).threads()[record.key]
    assert [c.content.text for c in thread] == ["first, edited", "answer", "last"]
    assert last.content.order == 3
    with pytest.raises(StoreError):
        store.change_comment(group, anna.key, record.key, "not a comment")


def test_full_group_still_accepts_changes(store, group, anna, ben):
    record = store.create(group, anna.key, expense(anna))
    store.max_records = 3
    new = [
        ben.sign(store, group, expense(ben), id=bytes([i]) * 16).to_envelope() for i in (1, 2, 3)
    ]
    assert [o for o, _ in store.receive(group, new)] == [
        Outcome.NEW,
        Outcome.GROUP_FULL,
        Outcome.GROUP_FULL,
    ]
    with pytest.raises(StoreError, match="full"):
        store.create(group, anna.key, expense(anna))
    store.change(group, anna.key, record.key, expense(anna, 7))
    assert not store.wants(group, (ben.me, b"9" * 16), 1, bytes(8))
    assert store.wants(group, record.key, 9, bytes(8))


def test_joining_twice_changes_nothing(store, group, anna):
    invite = Invite.new(store.info(group).keys.secret, "EUR", "Other name")
    assert store.join(anna.key, invite) == group
    assert store.info(group).name == "Trip"
    assert len(store.groups()) == 1
    # The same secret with another currency is another group
    assert store.join(anna.key, Invite.new(invite.secret, "USD", "Trip")) != group


def test_groups_of_the_same_name_are_separate(store, anna):
    a, b = (store.create_group(anna.key, "Trip", "EUR") for _ in range(2))
    store.create(a, anna.key, expense(anna))
    assert len(store.state(a).timeline()) == 1
    assert store.state(b).timeline() == []


def test_joining_needs_name_and_known_currency(anna):
    with pytest.raises(StoreError):
        Store().create_group(anna.key, "Trip", "EUR")
    with pytest.raises(StoreError, match="XYZ"):
        new_store(anna).join(anna.key, Invite.new(b"s" * 32, "XYZ", "Trip"))


def test_deleting_a_group_forgets_everything_but_shared_files(anna, tmp_path):
    path = tmp_path / "x.db"
    store = new_store(anna, path)
    a, b = (store.create_group(anna.key, "Trip", "EUR") for _ in range(2))
    shared, alone = (Attachment(c * 32, "f", "image/png", 1) for c in (b"s", b"a"))
    store.create(a, anna.key, expense(anna, title="findme", attachments=(shared, alone)))
    store.create(b, anna.key, expense(anna, attachments=(shared,)))
    secret = store.info(a).keys.secret
    assert store.delete_group(a) == {alone.hash}
    assert not store.has_group(a)
    with pytest.raises(StoreError):
        store.state(a)
    rows = store._db.execute("SELECT * FROM records WHERE group_id = ?", (a,)).fetchall()
    assert rows == []
    for file in tmp_path.glob("x.db*"):
        assert b"findme" not in file.read_bytes()
        assert secret not in file.read_bytes()
    store.close()


def test_files_no_longer_named_are_reported_once(store, group, anna):
    file = Attachment(b"a" * 32, "f", "image/png", 1)
    record = store.create(group, anna.key, expense(anna, attachments=(file,)))
    other = store.create(group, anna.key, expense(anna, attachments=(file,)))
    store.change(group, anna.key, record.key, expense(anna))
    assert store.take_unused_files() == set()
    store.delete(group, anna.key, other.key)
    assert store.take_unused_files() == {file.hash}
    assert store.take_unused_files() == set()


def test_rename(store, group, anna):
    store.set_profile(anna.key, "Anne")
    assert store.state(group).members()[anna.me][0] == "Anna"
    record = store.rename_member(group, anna.key, "Anne")
    assert (record.rev, record.id) == (2, MEMBER_ID)
    assert store.state(group).members()[anna.me][0] == "Anne"
    store.rename_group(group, " Kreta ")
    assert store.info(group).name == "Kreta"
    with pytest.raises(ValueError):
        store.rename_group(group, "")
    with pytest.raises(StoreError):
        store.set_profile(anna.key, " ")


def test_damaged_rows_are_left_out_and_repaired(anna, ben, tmp_path):
    path = tmp_path / "x.db"
    store = new_store(anna, path)
    group = store.create_group(anna.key, "Trip", "EUR")
    record = ben.sign(store, group, expense(ben))
    store.receive(group, [record.to_envelope()])
    store.close()
    db = sqlite3.connect(path)
    db.execute("UPDATE records SET rev = 7 WHERE author = ?", (ben.me,))
    db.commit()
    db.close()

    store = Store(path)
    assert store.state(group).timeline() == []
    assert len(store.state(group).damaged) == 1
    assert store.wants(group, record.key, 1, bytes(8))
    assert store.receive(group, [record.to_envelope()])[0][0] is Outcome.REPLACED
    assert not store.state(group).damaged
    store = _reopen(store, path)
    assert len(store.state(group).timeline()) == 1
    store.close()


def test_a_failed_write_changes_neither_memory_nor_disk(store, group, anna, monkeypatch):
    before = store.state(group).digest()
    original = Store._write_member

    def fail(self, record):
        raise sqlite3.OperationalError("disk full")

    monkeypatch.setattr(Store, "_write_member", fail)
    with pytest.raises(sqlite3.OperationalError):
        store.create(group, anna.key, expense(anna))
    monkeypatch.setattr(Store, "_write_member", original)
    assert store.state(group).digest() == before
    store.create(group, anna.key, expense(anna))


def test_two_threads_can_write(store, group, anna, ben):
    envelopes = [
        ben.sign(store, group, expense(ben), id=i.to_bytes(16) or b"x").to_envelope()
        for i in range(1, 101)
    ]

    def receive():
        for envelope in envelopes:
            store.receive(group, [envelope])

    thread = threading.Thread(target=receive)
    thread.start()
    for _ in range(100):
        store.create(group, anna.key, expense(anna))
        with store.lock:
            store.state(group).digest()
    thread.join()
    assert len(store.state(group).timeline()) == 200


def test_profile_of_another_key_can_not_sign(store, group):
    assert not store.can_sign(generate_private_key())


class _CheckingLock:
    """Compares memory and database whenever other threads may get in."""

    def __init__(self, store):
        self._store, self._lock, self._depth = store, store.lock, 0
        self.releases = 0

    def __enter__(self):
        self._lock.acquire()
        self._depth += 1

    def __exit__(self, *_):
        if self._depth == 1:
            self.releases += 1
            self._check()
        self._depth -= 1
        self._lock.release()

    def _check(self):
        db, groups = self._store._db, self._store._groups
        row = db.execute("SELECT public_key, name FROM profile").fetchone()
        assert row == self._store._profile
        names = dict(db.execute("SELECT group_id, name FROM groups"))
        assert names == {id_: g.info.name for id_, g in groups.items()}
        stored = set(db.execute("SELECT group_id, author, id, rev FROM records"))
        assert stored == {
            (r.group, *r.key, r.rev) for g in groups.values() for r in g.state.records()
        }


def test_other_threads_never_see_memory_behind_the_database(store, group, anna, ben):
    lock = store.lock = _CheckingLock(store)
    store.set_profile(anna.key, "Anna B.")
    store.rename_member(group, anna.key, "Anna B.")
    second = store.create_group(anna.key, "Flat", "EUR")
    store.rename_group(second, "House")
    record = store.create(group, anna.key, expense(anna))
    store.change(group, anna.key, record.key, expense(anna, title="New"))
    comment = store.add_comment(group, anna.key, record.key, "Hi")
    store.change_comment(group, anna.key, comment.key, "Hello")
    store.delete(group, anna.key, record.key)
    store.receive(group, [ben.sign(store, group, expense(ben)).to_envelope()])
    store.delete_group(second)
    assert lock.releases > 10
