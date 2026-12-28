"""Regression tests for syncing between devices: two App instances with real
databases and signatures, records handed over the way network.py does it."""

import json
import time
from unittest.mock import patch

import pytest
import trio

import crypto
import network
import storage
from models import Attachment, Expense, Settlement, Split, User, UserComment, split_equally
from tests.test_gui import _make_bare_app, root  # noqa: F401  (root is a fixture)

GROUP_KEY = b"k" * 32


class Device:
    def __init__(self, tk_root):
        self.key = crypto.generate_private_key()
        self.pubkey = crypto.get_public_key_hex(self.key)
        self.db = storage.init_db(":memory:")
        self.app = _make_bare_app(tk_root, self.db, own_pubkey=self.pubkey)
        self.app._own_key = self.key
        self.app._own_name = self.pubkey[:4]
        self.app._lamport_clock = 0
        self.app._schedule_refresh = self.app._refresh  # no Tk timer on a bare app
        self.net = network.P2PNetwork(
            GROUP_KEY, "t", network.NetworkCallbacks(), db=self.db, group_id="g1"
        )

    def add_expense(self, amount, payer, debtors, group_id="g1", **kw):
        e = Expense.create(group_id, "Dinner", amount, self.pubkey, category="Other", **kw)
        e.splits = split_equally(e.id, amount, payer, debtors, author_pubkey=self.pubkey)
        self.app._save_expense(e)
        return e

    def receive(self, record) -> bool:
        """Encrypt, decrypt and verify like the network does, then merge."""
        blob = crypto.encrypt_record(record, GROUP_KEY).hex()
        rec = self.net._decrypt_and_verify(blob, type(record))
        if rec is None:
            return False
        getattr(self.app, f"_on_net_{type(record).__name__.lower()}")(rec)
        return True

    def pull_from(self, other: "Device") -> None:
        """One direction of the history sync."""
        delta = storage.get_records_unknown_to(
            other.db, storage.get_lamport_map(self.db, "g1"), "g1"
        )
        for table, cls in (
            ("expenses", Expense),
            ("settlements", Settlement),
            ("splits", Split),
            ("attachments", Attachment),
        ):
            for row in delta[table]:
                assert self.receive(cls.from_wire_dict(dict(row)))

    def expense(self):
        (e,) = self.app._load_expenses()
        return e

    def balances(self):
        return self.app._get_cached_ledger(self.app._load_expenses(), self.app._load_settlements())[
            0
        ]


@pytest.fixture
def devices(root):  # noqa: F811
    a, b = Device(root), Device(root)
    yield a, b
    a.db.close()
    b.db.close()


def _signed_settlement(author: Device, frm, to, lamport=1, **kw):
    s = Settlement.create("g1", frm, to, 500, author.pubkey, lamport_clock=lamport, **kw)
    s.signature = crypto.sign_record(s, author.key)
    return s


# -- wrong data ---------------------------------------------------------------


def test_every_network_callback_has_its_app_handler():
    from gui import App

    for name in ("expense", "settlement", "comment", "split", "attachment", "user"):
        assert hasattr(App, f"_on_net_{name}")


def test_settlement_reaches_peer(devices):
    a, b = devices
    assert b.receive(_signed_settlement(a, a.pubkey, b.pubkey, note="thanks"))
    (s,) = b.app._load_settlements()
    assert (s.amount, s.note) == (500, "thanks")


def test_payer_other_than_author_gets_the_credit_on_both_devices(devices):
    a, b = devices
    a.add_expense(1000, b.pubkey, [a.pubkey, b.pubkey])
    b.pull_from(a)
    for d in (a, b):
        assert d.balances() == {a.pubkey: -500, b.pubkey: 500}
        assert d.expense().payer_key == b.pubkey


def test_ledger_is_recomputed_when_splits_arrive_after_the_expense(devices):
    a, b = devices
    e = a.add_expense(1000, a.pubkey, [a.pubkey, b.pubkey])
    splits, e.splits = e.splits, []
    b.receive(e)
    assert not any(b.balances().values())
    for s in splits:
        b.receive(s)
    assert b.app._cached_balances == {a.pubkey: 500, b.pubkey: -500}


@pytest.mark.parametrize("splits_first", [False, True])
def test_edit_replaces_splits_on_offline_peer(devices, splits_first):
    a, b = devices
    a.add_expense(1000, a.pubkey, [a.pubkey, b.pubkey])
    b.pull_from(a)

    e = a.expense()
    e.amount = 2000
    e.splits = split_equally(e.id, 2000, a.pubkey, [a.pubkey, b.pubkey], author_pubkey=a.pubkey)
    a.app._save_expense(e)
    if splits_first:
        for s in e.splits:
            b.receive(s)
        assert [s.amount for s in b.expense().splits] == [500, 500]  # still the old version
    a.pull_from(b)  # must not bring the old splits back
    b.pull_from(a)
    a.pull_from(b)

    for d in (a, b):
        assert [s.amount for s in d.expense().splits] == [1000, 1000]
        assert len(storage.get_splits(d.db, e.id)) == 2


def test_stale_split_is_rejected(devices):
    a, b = devices
    e = a.add_expense(1000, a.pubkey, [a.pubkey])
    old = e.splits[0]
    b.receive(old)
    e = a.expense()
    e.splits = split_equally(e.id, 1000, a.pubkey, [a.pubkey], author_pubkey=a.pubkey)
    a.app._save_expense(e)
    b.pull_from(a)
    b.receive(old)
    assert [s.id for s in b.expense().splits] == [e.splits[0].id]


def test_filters_show_everything_by_default():
    """App.__init__ used "Alle" while every comparison is against "All"."""
    import inspect

    from gui import App

    assert '"Alle"' not in inspect.getsource(App)


def test_delete_expense_completes_and_syncs(devices):
    a, b = devices
    a.add_expense(1000, a.pubkey, [a.pubkey, b.pubkey])
    b.pull_from(a)
    published = []
    a.app._network = type(
        "Net", (), {"publish_expense": lambda self, e: published.append(e), "_peers": set()}
    )()
    with patch("gui.mb.askyesno", return_value=True):
        a.app._delete_expense(a.expense())
    assert "0 expenses" in a.app._total_label.cget("text")  # view was refreshed
    assert b.receive(published[0])
    assert b.app._load_expenses() == []
    assert storage.get_splits(b.db, published[0].id) == []


def test_only_the_author_can_delete_a_settlement(devices):
    a, b = devices
    s = _signed_settlement(b, b.pubkey, a.pubkey)
    a.receive(s)
    with patch("gui.mb.showerror") as err, patch("gui.mb.askyesno", return_value=True):
        a.app._delete_settlement(a.app._load_settlements()[0])
    err.assert_called_once()
    assert len(a.app._load_settlements()) == 1

    b.receive(s)
    with patch("gui.mb.askyesno", return_value=True):
        b.app._delete_settlement(b.app._load_settlements()[0])
    a.pull_from(b)
    assert a.app._load_settlements() == []


@pytest.mark.parametrize("replacement", [None, "new.png"])
def test_attachment_can_be_removed_and_replaced(devices, tmp_path, replacement):
    a, b = devices
    storage.set_paths(":memory:", str(tmp_path))
    e = a.add_expense(1000, a.pubkey, [a.pubkey])
    e.attachment = Attachment.create(e.id, "a" * 64, "old.png", a.pubkey)
    a.app._save_expense(e)
    b.pull_from(a)
    assert b.expense().attachment.filename == "old.png"

    e = a.expense()
    e.attachment = Attachment.create(e.id, "b" * 64, replacement, a.pubkey) if replacement else None
    a.app._save_expense(e)
    b.pull_from(a)
    for d in (a, b):
        att = d.expense().attachment
        assert (att.filename if att else None) == replacement


def test_unchanged_attachment_survives_an_edit(devices, tmp_path):
    a, _ = devices
    storage.set_paths(":memory:", str(tmp_path))
    e = a.add_expense(1000, a.pubkey, [a.pubkey])
    e.attachment = Attachment.create(e.id, "a" * 64, "r.png", a.pubkey)
    a.app._save_expense(e)
    a.app._save_expense(a.expense())
    assert a.expense().attachment.filename == "r.png"


# -- streams ------------------------------------------------------------------


class FakeStream:
    """Enforces libp2p's write limit and returns data in partial reads."""

    def __init__(self, incoming=b""):
        self.incoming = incoming
        self.written = b""

    async def read(self, n):
        n = min(n, 1000)
        out, self.incoming = self.incoming[:n], self.incoming[n:]
        return out

    async def write(self, data):
        assert len(data) <= 65535
        self.written += data

    async def close(self):
        pass


def test_history_is_served_for_large_requests(devices):
    a, _ = devices
    e = a.add_expense(1000, a.pubkey, [a.pubkey])
    known = {"expenses": {f"{i:036d}": 1 for i in range(3000)}}
    req = json.dumps({"topic": a.net.topic_id, "known": known}).encode() + b"\n"
    assert len(req) > 65535
    stream = FakeStream(req)
    trio.run(a.net._history_serve_handler, stream)
    packets = [json.loads(line) for line in stream.written.splitlines() if line]
    assert packets[0]["id"] == e.id
    assert packets[-1]["type"] == "lamport_map"


# -- security -----------------------------------------------------------------


def _request_file(device, name: str) -> bytes:
    stream = FakeStream(name.encode())
    trio.run(device.net._file_serve_handler, stream)
    return stream.written


def test_file_protocol_serves_only_attachments_of_this_group(devices, tmp_path):
    a, _ = devices
    store = tmp_path / "attachments"
    storage.set_paths(":memory:", str(store))

    def attach(group_id, data):
        sha = crypto.hash_bytes(data)
        storage.save_attachment_file(data, sha)
        e = a.add_expense(1000, a.pubkey, [a.pubkey])
        if group_id != "g1":
            a.db.execute("UPDATE expenses SET group_id=? WHERE id=?", (group_id, e.id))
        att = Attachment.create(e.id, sha, "r.png", a.pubkey)
        att.signature = crypto.sign_record(att, a.key)
        a.app._store_attachment(att)
        return sha

    assert _request_file(a, attach("g1", b"mine")).endswith(b"\0\0\0\0")
    assert _request_file(a, attach("other", b"secret")) == b""

    secret = tmp_path / "config.json"
    secret.write_text("PRIVATE KEY")
    # Pad to the expected 64 characters with redundant slashes
    relative = "..".ljust(64 - len("config.json"), "/") + "config.json"
    assert (store / relative).read_text() == "PRIVATE KEY"
    assert len(relative) == 64
    assert _request_file(a, relative) == b""


def test_attachment_with_path_as_hash_is_rejected(devices):
    a, b = devices
    att = Attachment.create("e1", "../" * 20 + "evil", "x.png", a.pubkey)
    att.signature = crypto.sign_record(att, a.key)
    assert not b.receive(att)


def test_child_records_of_other_groups_are_not_shared(devices):
    a, _ = devices
    ids = {}
    for group in ("g1", "other"):
        e = a.add_expense(1000, a.pubkey, [a.pubkey])
        ids[group] = e.id
        att = Attachment.create(e.id, "a" * 64, "r.png", a.pubkey)
        a.app._store_attachment(att)
        storage.save_comment_user(
            a.db,
            id=f"c-{group}",
            belongs_to=e.id,
            timestamp=1,
            lamport_clock=1,
            author_pubkey=a.pubkey,
            comment="hi",
            signature="",
        )
    a.db.execute("UPDATE expenses SET group_id='other' WHERE id=?", (ids["other"],))

    delta = storage.get_records_unknown_to(a.db, {}, "g1")
    known = storage.get_lamport_map(a.db, "g1")
    for table in ("splits", "attachments", "comments"):
        assert [r["belongs_to"] for r in delta[table]] == [ids["g1"]]
        assert len(known[table]) == 1


def test_records_for_another_group_are_rejected(devices):
    a, b = devices
    e = Expense.create("other", "x", 1, a.pubkey)
    e.signature = crypto.sign_record(e, a.key)
    assert not b.receive(e)
    assert not b.net._is_acceptable(User.create(a.pubkey, "Mallory", "other"))


def test_member_cannot_overwrite_or_extend_foreign_expense(devices):
    a, b = devices
    e = a.add_expense(1000, a.pubkey, [a.pubkey])

    hijack = Expense.create("g1", "hijacked", 1, b.pubkey, lamport_clock=99)
    hijack.id = e.id
    hijack.signature = crypto.sign_record(hijack, b.key)
    a.receive(hijack)

    split = Split.create(e.id, a.pubkey, b.pubkey, 9999, b.pubkey, lamport_clock=99)
    split.signature = crypto.sign_record(split, b.key)
    a.receive(split)

    att = Attachment.create(e.id, "c" * 64, "evil.png", b.pubkey, lamport_clock=99)
    att.signature = crypto.sign_record(att, b.key)
    a.receive(att)

    got = a.expense()
    assert (got.description, got.amount, got.attachment) == ("Dinner", 1000, None)
    assert [s.amount for s in got.splits] == [1000]


def test_member_cannot_overwrite_foreign_settlement(devices):
    a, b = devices
    s = _signed_settlement(a, a.pubkey, b.pubkey)
    a.receive(s)
    hijack = _signed_settlement(b, a.pubkey, b.pubkey, lamport=99)
    hijack.id, hijack.is_deleted = s.id, 1
    hijack.signature = crypto.sign_record(hijack, b.key)
    a.receive(hijack)
    assert len(a.app._load_settlements()) == 1


def test_expense_with_forged_embedded_splits_is_rejected(devices):
    a, b = devices
    e = a.add_expense(1000, a.pubkey, [a.pubkey, b.pubkey])
    genuine, e.splits = e.splits, [Split.create(e.id, a.pubkey, b.pubkey, 99999, a.pubkey)]
    assert not b.receive(e)
    e.splits = genuine
    assert b.receive(e)
    assert [s.amount for s in b.expense().splits] == [500, 500]


# -- compatibility ------------------------------------------------------------


def test_old_database_gets_attachment_tombstone_column(tmp_path):
    path = tmp_path / "old.db"
    db = storage.init_db(str(path))
    db.execute("ALTER TABLE attachments DROP COLUMN is_deleted")
    db.commit()
    db.close()
    path.chmod(0o644)

    db = storage.init_db(str(path))
    assert storage.get_attachments(db, "e1") == []
    db.close()
    assert path.stat().st_mode & 0o077 == 0


def test_tombstone_changes_signature_but_active_attachment_format_is_unchanged():
    att = Attachment("i", "e", int(time.time()), 1, "pk", "s", "f", None, None)
    active = att.canonical_bytes()
    assert active == f"i|e|s|f||0|pk|{att.timestamp}|1".encode()
    att.is_deleted = 1
    assert att.canonical_bytes() != active


def test_download_stops_at_eof_sentinel(devices, tmp_path):
    """libp2p raises StreamEOF (not b"") when reading past the end, which used
    to discard every completely downloaded file."""
    a, _ = devices
    storage.set_paths(":memory:", str(tmp_path))
    data = b"receipt" * 5000
    sha = crypto.hash_bytes(data)
    frames = b""
    for i in range(0, len(data), network.CHUNK_SIZE):
        frame = crypto.encrypt_chunk(data[i : i + network.CHUNK_SIZE], GROUP_KEY)
        frames += len(frame).to_bytes(4, "big") + frame

    class Stream(FakeStream):
        async def read(self, n):
            if not self.incoming:
                raise EOFError
            return await super().read(n)

    class Host:
        async def new_stream(self, *_):
            return Stream(frames + b"\0\0\0\0")

    a.net._host = Host()
    peer = "16Uiu2HAmGe5WYeKeMySnhkeiWUVrMHNsiha8pEhceYQ418Soujzt"
    assert trio.run(a.net._download_file, peer, sha)
    assert (tmp_path / sha).read_bytes() == data


# -- ids bound to their author ------------------------------------------------


def _one_of_each(author: Device):
    e = Expense.create("g1", "Dinner", 1000, author.pubkey, category="Other")
    s = Settlement.create("g1", author.pubkey, "x", 500, author.pubkey)
    return [
        e,
        s,
        Split.create(e.id, author.pubkey, author.pubkey, 1000, author.pubkey),
        Attachment.create(e.id, "a" * 64, "r.png", author.pubkey),
        UserComment.create(e.id, "hi", author.pubkey),
    ]


def _table_ids(db, record):
    table = {
        Expense: "expenses",
        Settlement: "settlements",
        Split: "split",
        Attachment: "attachments",
        UserComment: "comments_user",
    }[type(record)]
    return [r["id"] for r in db.execute(f"SELECT id FROM {table} WHERE author_pubkey<>''")]


@pytest.mark.parametrize("index", range(5))
def test_foreign_id_cannot_be_occupied_before_the_original_arrives(devices, root, index):  # noqa: F811
    """b has never seen a's record when mallory sends one with the same id."""
    a, b = devices
    b.app._on_net_usercomment = b.app._on_net_comment
    mallory = Device(root)
    original = _one_of_each(a)[index]
    original.signature = crypto.sign_record(original, a.key)

    forged = _one_of_each(mallory)[index]
    forged.id, forged.lamport_clock = original.id, 99
    forged.signature = crypto.sign_record(forged, mallory.key)
    assert not b.receive(forged)
    assert _table_ids(b.db, forged) == []

    assert b.receive(original)
    assert _table_ids(b.db, original) == [original.id]
    mallory.db.close()


@pytest.mark.parametrize("index", [2, 3])
def test_split_and_attachment_for_unknown_foreign_expense_are_rejected(devices, index):
    a, b = devices
    rec = _one_of_each(b)[index]
    rec.belongs_to = _one_of_each(a)[0].id  # expense not known to the receiver
    rec.signature = crypto.sign_record(rec, b.key)
    assert not a.receive(rec)


def test_legacy_uuid_ids_are_refused(devices):
    a, b = devices
    e = _one_of_each(a)[0]
    e.id = "550e8400-e29b-41d4-a716-446655440000"
    e.signature = crypto.sign_record(e, a.key)
    assert not b.receive(e)
