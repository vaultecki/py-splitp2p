# Copyright 2025 ecki
# SPDX-License-Identifier: Apache-2.0

"""The sync state machine with simulated devices: no sockets, no waiting."""

import random
from typing import Any

import pytest

from splitp2p import sync as sync_module
from splitp2p.attachments import FileStore
from splitp2p.crypto import generate_private_key, public_key, sha256
from splitp2p.messages import GetBlob, GetSummary, Hello, NotFound, PushRecords, Summary
from splitp2p.records import Attachment, Expense, Settlement, Share
from splitp2p.storage import Store
from splitp2p.sync import (
    Changed,
    Disconnect,
    FileReceived,
    GroupFull,
    OwnReplaced,
    SendRequest,
    Sync,
    Synced,
)


class Device:
    def __init__(self, name, tmp_path=None, key=None):
        self.name = name
        self.peer = name.encode()
        self.key = key or generate_private_key()
        self.me = public_key(self.key)
        self.store = Store()
        self.store.set_profile(self.key, name)
        self.files: Any = FileStore(tmp_path / name) if tmp_path else None
        self.sync = Sync(self.peer, self.key, self.store, self.files)
        self.events = []

    def add(self, group, title="Dinner", amount=1000, now=0.0, attachments=()):
        shares = (Share(self.me, amount),)
        content = Expense(title, amount, self.me, 20_000, 0, 1, shares, attachments=attachments)
        record = self.store.create(group, self.key, content)
        self.sync.created(now, record)
        return record

    def titles(self, group):
        contents: list[Any] = [r.content for r in self.store.state(group).timeline()]
        return sorted(c.title for c in contents)


class Net:
    """Delivers requests at once. `links` are pairs of connected devices."""

    def __init__(self, *devices):
        self.devices = {d.peer: d for d in devices}
        self.links = set()
        self.now = 0.0
        self.requests = 0
        self.lost = lambda sender, receiver: False

    def link(self, a, b):
        self.links |= {(a.peer, b.peer), (b.peer, a.peer)}
        a.sync.connected(self.now, b.peer)
        b.sync.connected(self.now, a.peer)

    def unlink(self, a, b):
        self.links -= {(a.peer, b.peer), (b.peer, a.peer)}
        a.sync.disconnected(self.now, b.peer)
        b.sync.disconnected(self.now, a.peer)

    def run(self, seconds=0):
        end = self.now + seconds
        while True:
            self._deliver()
            if self.now >= end:
                return
            self.now += 1
            for device in self.devices.values():
                device.sync.tick(self.now)

    def _deliver(self):
        for _ in range(100_000):
            actions = [(d, a) for d in self.devices.values() for a in d.sync.take_actions()]
            if not actions:
                return
            for device, action in actions:
                if not isinstance(action, SendRequest):
                    device.events.append(action)
                    if isinstance(action, Disconnect):
                        self.unlink(device, self.devices[action.peer])
                    continue
                self.requests += 1
                if (device.peer, action.peer) not in self.links:
                    device.sync.response(self.now, action.tag, None)
                    continue
                other = self.devices[action.peer]
                if self.lost(device, other):
                    continue
                answer = other.sync.request(self.now, device.peer, action.data)
                device.sync.response(self.now, action.tag, answer)
        raise AssertionError("the devices never come to rest")


def _group(*devices, currency="EUR"):
    first, *others = devices
    group = first.store.create_group(first.key, "Trip", currency)
    invite = first.store.info(group).invite()
    for device in others:
        assert device.store.join(device.key, invite) == group
    for device in devices:
        device.sync.recheck(0.0)
        device.sync.take_actions()
    return group


def _same(group, *devices):
    return len({d.store.state(group).digest() for d in devices}) == 1


def test_devices_become_equal_after_connecting():
    a, b = Device("a"), Device("b")
    group = _group(a, b)
    a.add(group, "Taxi")
    b.add(group, "Hotel")
    net = Net(a, b)
    net.link(a, b)
    net.run()
    assert a.titles(group) == b.titles(group) == ["Hotel", "Taxi"]
    assert _same(group, a, b)
    assert Synced(group, b.peer) in a.events
    status = a.sync.status(group)
    assert status.peers == ((b.peer, b.me),)
    assert status.last_sync


def test_new_records_changes_and_deletions_arrive_at_once():
    a, b = Device("a"), Device("b")
    group = _group(a, b)
    net = Net(a, b)
    net.link(a, b)
    net.run()
    record = a.add(group, "Taxi")
    net.run()
    assert b.titles(group) == ["Taxi"]
    changed = Settlement(a.me, b.me, 500, 20_000)
    a.sync.created(0, a.store.create(group, a.key, changed))
    a.sync.created(0, a.store.delete(group, a.key, record.key))
    net.run()
    assert len(b.store.state(group).timeline()) == 1
    assert _same(group, a, b)


def test_records_travel_through_a_third_device():
    a, b, c = Device("a"), Device("b"), Device("c")
    group = _group(a, b, c)
    net = Net(a, b, c)
    net.link(a, b)
    net.link(b, c)
    net.run()
    a.add(group, "Taxi")
    net.run()
    assert c.titles(group) == ["Taxi"]


def test_many_records_need_several_pages(monkeypatch):
    monkeypatch.setattr(sync_module, "MAX_SUMMARY", 2_000)
    monkeypatch.setattr(sync_module, "MAX_ENVELOPES", 3_000)
    a, b = Device("a"), Device("b")
    group = _group(a, b)
    for i in range(150):
        a.add(group, f"a{i}")
        b.add(group, f"b{i}")
    net = Net(a, b)
    net.link(a, b)
    net.run()
    assert len(b.titles(group)) == 300
    assert _same(group, a, b)


def test_equal_devices_are_quiet():
    a, b = Device("a"), Device("b")
    group = _group(a, b)
    net = Net(a, b)
    net.link(a, b)
    net.run(5)
    net.requests = 0
    net.run(300)
    assert net.requests <= 12  # one greeting per minute and direction
    assert _same(group, a, b)


def test_lost_messages_are_made_up_for():
    rng = random.Random(1)
    devices = [Device(n) for n in "abc"]
    group = _group(*devices)
    net = Net(*devices)
    net.lost = lambda *_: rng.random() < 0.4
    for i, x in enumerate(devices):
        for y in devices[i + 1 :]:
            net.link(x, y)
    for i in range(20):
        rng.choice(devices).add(group, f"x{i}", now=net.now)
        net.run(5)
    net.lost = lambda *_: False
    net.run(200)
    assert _same(group, *devices)
    assert len(devices[0].titles(group)) == 20


def test_groups_stay_apart():
    a, b, c = Device("a"), Device("b"), Device("c")
    ab, bc = _group(a, b), _group(b, c)
    b.add(ab, "secret")
    b.add(bc, "other")
    net = Net(a, b, c)
    for x, y in ((a, b), (b, c), (a, c)):
        net.link(x, y)
    net.run(5)
    assert a.titles(ab) == ["secret"]
    assert c.titles(bc) == ["other"]
    assert not c.store.has_group(ab)


def test_strangers_are_disconnected():
    a, b = Device("a"), Device("b")
    _group(a)
    _group(b)
    net = Net(a, b)
    net.link(a, b)
    net.run(29)
    assert net.links
    net.run(2)
    assert not net.links
    assert Disconnect(b.peer) in a.events


def test_joining_while_connected_syncs():
    a, b = Device("a"), Device("b")
    group = _group(a)
    a.add(group, "Taxi")
    net = Net(a, b)
    net.link(a, b)
    net.run(3)
    b.store.join(b.key, a.store.info(group).invite())
    b.sync.recheck(net.now)
    net.run(2)
    assert b.titles(group) == ["Taxi"]
    b.store.delete_group(group)
    b.sync.recheck(net.now)
    net.run(65)
    assert Changed(group) in b.events


def test_wrong_proof_blocks_the_peer():
    a, b = Device("a"), Device("b")
    group = _group(a, b)
    a.add(group, "Taxi")
    b.sync._local = b"b"
    keys = a.store.info(group).keys
    a.sync.connected(0, b.peer)
    from splitp2p.messages import encode_message

    bad = Hello(bytes(32), b.me, bytes(64))
    assert a.sync.request(0, b.peer, keys.seal(b.peer, a.peer, encode_message(bad))) is None
    good: Any = b.sync._greeting(group)
    assert a.sync.request(0, b.peer, keys.seal(b.peer, a.peer, encode_message(good))) is None


def _ask(device, sender, group, request, response_type=None):
    from splitp2p.messages import decode_response, encode_message

    keys = device.store.info(group).keys
    data = keys.seal(sender, device.peer, encode_message(request))
    answer = device.sync.request(0, sender, data)
    if answer is None:
        return None
    return decode_response(keys.open(device.peer, sender, answer, data[:24]), request)


def test_foreign_and_replayed_messages_get_no_answer():
    a, b = Device("a"), Device("b")
    group = _group(a, b)
    a.sync.connected(0, b.peer)
    from splitp2p.messages import encode_message

    keys = a.store.info(group).keys
    data = keys.seal(b.peer, a.peer, encode_message(GetSummary()))
    assert a.sync.request(0, b.peer, data)
    assert a.sync.request(0, b"other", data) is None  # recorded by someone else
    assert a.sync.request(0, b.peer, b"garbage") is None
    assert a.sync.request(0, b.peer, b"") is None


def test_impossible_summary_is_refused():
    a, b = Device("a"), Device("b")
    group = _group(a, b)
    net = Net(a, b)
    net.link(a, b)
    net.run()
    session: Any = a.sync._session(b.peer, group)
    for summary in (
        Summary([(b"\2" * 32, [(b"\1" * 16, 1, bytes(8))]), (b"\1" * 32, [])], True),
        Summary([], True),
        Summary([(b"\1" * 32, [(b"\2" * 16, 1, bytes(8)), (b"\1" * 16, 1, bytes(8))])], False),
    ):
        session.current = sync_module._Pass(bytes(32), after=(b"\3" * 32, bytes(16)))
        a.sync._summary_arrived(0, b.peer, group, summary)
        assert session.current is None


def test_announced_but_missing_records_are_not_asked_for_forever():
    a, b = Device("a"), Device("b")
    group = _group(a, b)
    record = a.add(group)
    # a announces the record but can't deliver it
    original = sync_module._requested
    net = Net(a, b)
    sync_module._requested = lambda state, request, limit: []
    try:
        net.link(a, b)
        net.run(5)
        net.requests = 0
        net.run(300)
    finally:
        sync_module._requested = original
    assert b.store.state(group).get(record.key) is None
    assert net.requests <= 40


def test_full_group_is_reported_and_keeps_accepting_changes():
    a, b = Device("a"), Device("b")
    group = _group(a, b)
    first = a.add(group, "first")
    net = Net(a, b)
    net.link(a, b)
    net.run()
    b.store.max_records = b.store.state(group).rows
    a.add(group, "second")
    a.sync.created(0, a.store.delete(group, a.key, first.key))
    net.run()
    assert GroupFull(group) in b.events
    assert b.titles(group) == []


def test_own_content_replaced_by_another_device_is_reported():
    key = generate_private_key()
    a, b = Device("a", key=key), Device("b", key=key)
    group = _group(a, b)
    record = a.add(group, "Taxi")
    b.store.receive(group, [record.to_envelope()])
    from dataclasses import replace

    a.store.change(group, key, record.key, replace(record.content, title="A"))
    b.store.change(group, key, record.key, replace(record.content, title="B"))
    net = Net(a, b)
    net.link(a, b)
    net.run()
    assert _same(group, a, b)
    replaced = [e for d in (a, b) for e in d.events if isinstance(e, OwnReplaced)]
    assert record.key in [e.key for e in replaced]


def test_invalid_records_do_not_stop_the_valid_ones():
    a, b = Device("a"), Device("b")
    group = _group(a, b)
    net = Net(a, b)
    net.link(a, b)
    net.run()
    record = b.add(group, "ok")
    ack = _ask(a, b.peer, group, PushRecords([b"junk", record.to_envelope()]))
    assert (ack.accepted, ack.rejected) == (1, 1)


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------


def _attach(device, group, data, name="bill.pdf", now=0.0):
    file = Attachment(sha256(data), name, "application/pdf", len(data))
    device.files.path(file.hash).write_bytes(data)
    device.add(group, "with file", now=now, attachments=(file,))
    return file


def test_files_arrive_by_themselves_in_pieces(tmp_path):
    a, b = Device("a", tmp_path), Device("b", tmp_path)
    group = _group(a, b)
    data = random.Random(1).randbytes(700_000)
    files = [_attach(a, group, data[i:]) for i in range(4)]
    net = Net(a, b)
    net.link(a, b)
    net.run(10)
    for i, file in enumerate(files):
        assert b.files.path(file.hash).read_bytes() == data[i:]
        assert FileReceived(group, file.hash) in b.events


def test_download_resumes_and_survives_damage(tmp_path):
    a, b = Device("a", tmp_path), Device("b", tmp_path)
    group = _group(a, b)
    data = random.Random(1).randbytes(700_000)
    file = _attach(a, group, data)
    b.files.append(file.hash, 0, data[:300_000])
    net = Net(a, b)
    net.link(a, b)
    net.run(3)
    assert b.files.has(file.hash)

    b.files.remove([file.hash])
    b.files.append(file.hash, 0, b"x" * 300_000)
    b.sync._groups[group].missing = None
    net.run(3)
    assert not b.files.has(file.hash)
    net.run(65)  # the second try starts from the beginning
    assert b.files.path(file.hash).read_bytes() == data


def test_next_device_is_asked_if_one_lacks_the_file(tmp_path):
    a, b, c = (Device(n, tmp_path) for n in "abc")
    group = _group(a, b, c)
    file = _attach(c, group, b"%PDF-hello")
    a.store.receive(group, [r.to_envelope() for r in c.store.state(group).records()])
    a.sync.recheck(0)
    net = Net(a, b, c)
    net.link(a, b)
    net.run(3)
    assert not b.files.has(file.hash)
    net.link(b, c)
    net.run(3)
    assert b.files.has(file.hash)


def test_files_are_only_served_within_their_group(tmp_path):
    a, b = Device("a", tmp_path), Device("b", tmp_path)
    group = _group(a, b)
    other = _group(a)
    file = _attach(a, other, b"%PDF-private")
    a.sync.connected(0, b.peer)
    assert _ask(a, b.peer, group, GetBlob(file.hash, 0)) == NotFound()
    known = _attach(a, group, b"%PDF-shared")
    assert _ask(a, b.peer, group, GetBlob(known.hash, 5)).data == b"shared"
    assert _ask(a, b.peer, group, GetBlob(known.hash, 11)) == NotFound()


@pytest.mark.parametrize("sizes, expected", [([5, 5], 1), ([6, 5], 2), ([20], 1), ([5, 20, 5], 3)])
def test_pushes_are_split_by_size(sizes, expected):

    parts = sync_module._split_by_size([bytes(s) for s in sizes], 10)
    assert len(parts) == expected
    assert [len(e) for p in parts for e in p] == sizes


def test_messages_through_a_relay_are_small(monkeypatch):
    a, b = Device("Anna"), Device("Ben")
    group = _group(a, b)
    for i in range(30):
        a.add(group, "x" * 100 + str(i))
    net = Net(a, b)
    net.link(a, b)
    for device, other in ((a, b), (b, a)):
        device.sync.set_relayed(other.peer, True)
    sizes = []
    original = sync_module._requested
    monkeypatch.setattr(sync_module, "MAX_RELAYED_ENVELOPES", 2_000)

    def requested(state, request, limit):
        envelopes = original(state, request, limit)
        sizes.append(sum(map(len, envelopes)))
        return envelopes

    monkeypatch.setattr(sync_module, "_requested", requested)
    net.run(3)
    assert b.titles(group) == a.titles(group)
    assert len(sizes) > 3
    assert max(sizes) <= 2_000


def test_files_wait_for_a_direct_connection(tmp_path):
    a, b = Device("Anna", tmp_path), Device("Ben", tmp_path)
    group = _group(a, b)
    source = tmp_path / "bill.pdf"
    source.write_bytes(b"%PDF-" + bytes(600_000))
    file = a.files.add(source)
    a.add(group, attachments=(file,))
    net = Net(a, b)
    net.link(a, b)
    for device, other in ((a, b), (b, a)):
        device.sync.set_relayed(other.peer, True)
    net.run(100)
    assert a.titles(group) == b.titles(group)
    assert b.sync.status(group).relayed == 1
    assert b.files.received(file.hash) == 0

    # b notices the direct connection first and is turned away once
    b.sync.set_relayed(a.peer, False)
    net.run(2)
    assert not b.files.has(file.hash)
    a.sync.set_relayed(b.peer, False)
    net.run(61)
    assert b.files.has(file.hash)
    assert b.sync.status(group).relayed == 0


def test_download_stops_when_only_a_relay_is_left(tmp_path):
    a, b = Device("Anna", tmp_path), Device("Ben", tmp_path)
    group = _group(a, b)
    source = tmp_path / "bill.pdf"
    source.write_bytes(b"%PDF-" + random.Random(1).randbytes(900_000))
    file = a.files.add(source)
    net = Net(a, b)
    net.link(a, b)
    net.run(1)
    serve = a.sync.request

    def serve_one_piece(now, peer, data):
        before = b.files.received(file.hash)
        if before:
            b.sync.set_relayed(a.peer, True)
        return serve(now, peer, data)

    a.sync.request = serve_one_piece  # type: ignore[method-assign]
    a.add(group, attachments=(file,), now=net.now)
    net.run(5)
    a.sync.request = serve  # type: ignore[method-assign]
    received = b.files.received(file.hash)
    assert 0 < received < file.size
    b.sync.set_relayed(a.peer, False)
    net.run(2)
    assert b.files.has(file.hash)
