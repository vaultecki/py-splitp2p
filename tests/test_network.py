# Copyright 2025 ecki
# SPDX-License-Identifier: Apache-2.0

"""The network node, mostly with real nodes on the loopback interface (no mDNS,
nothing leaves the machine)."""

import socket
import time
from typing import Any

import pytest
import trio

import network
from attachments import FileStore
from crypto import generate_private_key, public_key
from network import ConnectResult, Network
from records import Expense, Share
from storage import Store


def test_pick_port_uses_another_one_if_taken():
    with socket.socket() as sock:
        sock.bind(("0.0.0.0", 0))
        sock.listen()
        taken = sock.getsockname()[1]
        assert network.pick_port(taken) not in (0, taken)
    assert network.pick_port(0)
    port = network.pick_port(0)
    assert network.pick_port(port) == port


def test_random_port_is_unprivileged():
    assert all(10_000 <= network.random_port() < 32_000 for _ in range(100))


@pytest.mark.parametrize(
    "text, expected",
    [
        (" 192.168.1.42:8000 ", "/ip4/192.168.1.42/tcp/8000"),
        ("[2001:db8::1]:8001", "/ip6/2001:db8::1/tcp/8001"),
        ("/ip4/10.0.0.1/tcp/8000", "/ip4/10.0.0.1/tcp/8000"),
        (
            "/ip4/10.0.0.1/tcp/8000/p2p/16Uiu2HAmPN6nEpnyxKDcQxeXKhGtDFJjZHBTzrWvPfYpAdKFQKB1",
            "/ip4/10.0.0.1/tcp/8000/p2p/16Uiu2HAmPN6nEpnyxKDcQxeXKhGtDFJjZHBTzrWvPfYpAdKFQKB1",
        ),
    ],
)
def test_parse_peer_address_accepts(text, expected):
    assert network.parse_peer_address(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "",
        "192.168.1.42",
        "192.168.1.42:0",
        "192.168.1.42:99999",
        "192.168.1.999:8000",
        "2001:db8::1:8000",
        "[fe80::1%wlan0]:8000",
        "example.org:8000",
        "/ip4/10.0.0.1",
        "/ip4/10.0.0.1/udp/8000",
        "/nonsense",
    ],
)
def test_parse_peer_address_rejects(text):
    with pytest.raises(ValueError):
        network.parse_peer_address(text)


class FakeStream:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.written = b""

    async def read(self, n: int) -> bytes:
        n = min(n, 7)  # arrives in small pieces
        piece, self.data = self.data[:n], self.data[n:]
        return piece

    async def write(self, data: bytes) -> None:
        assert len(data) <= network.WRITE_SIZE
        self.written += data


def test_messages_have_a_length_in_front():
    async def main():
        out = FakeStream(b"")
        await network._write_message(out, b"x" * 40_000)
        assert out.written == (40_000).to_bytes(4) + b"x" * 40_000
        back = FakeStream(out.written)
        assert await network._read_length(back, 40_000) == 40_000
        assert await network._read_exactly(back, 40_000) == b"x" * 40_000
        with pytest.raises(ValueError):
            await network._read_length(FakeStream(out.written), 39_999)
        with pytest.raises(EOFError):
            await network._read_exactly(FakeStream(b"abc"), 4)

    trio.run(main)


def test_budget_makes_later_messages_wait(autojump_clock):
    order = []

    async def use(budget, name, size, seconds):
        async with budget.reserve(size):
            order.append(name)
            await trio.sleep(seconds)

    async def main():
        budget = network._Budget(10)
        async with trio.open_nursery() as nursery:
            nursery.start_soon(use, budget, "first", 8, 5)
            await trio.sleep(1)
            nursery.start_soon(use, budget, "second", 8, 1)
            await trio.sleep(1)
            assert order == ["first"]
        assert order == ["first", "second"]
        assert budget._free == 10

    trio.run(main, clock=autojump_clock)


@pytest.fixture
def autojump_clock():
    from trio.testing import MockClock

    return MockClock(autojump_threshold=0)


# ---------------------------------------------------------------------------
# Real nodes
# ---------------------------------------------------------------------------


class Device:
    def __init__(self, name: str, folder) -> None:
        self.key = generate_private_key()
        self.me = public_key(self.key)
        self.network_key = generate_private_key()
        self.store = Store()
        self.store.set_profile(self.key, name)
        self.files = FileStore(folder / name)
        self.events: list[Any] = []
        self.network: Any = None

    def start(self) -> None:
        self.network = Network(
            self.store,
            self.key,
            self.network_key,
            self.events.append,
            files=self.files,
            lan_discovery=False,
            local_only=True,
        )
        self.network.start()
        assert _wait_for(lambda: self.network.is_online)

    @property
    def address(self) -> str:
        return f"/ip4/127.0.0.1/tcp/{self.network.port}/p2p/{self.network.peer_id}"

    def add(self, group: bytes, title: str, attachments=()) -> None:
        shares = (Share(self.me, 100),)
        expense = Expense(title, 100, self.me, 20_000, 0, 1, shares, attachments=attachments)
        self.network.created(self.store.create(group, self.key, expense))

    def titles(self, group: bytes) -> set[str]:
        contents: list[Any] = [r.content for r in self.store.state(group).timeline()]
        return {c.title for c in contents}

    def connect_errors(self) -> list[str]:
        return [e.error for e in self.events if isinstance(e, ConnectResult)]


def _wait_for(condition, timeout=15) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def devices(tmp_path):
    started = [Device("Anna", tmp_path), Device("Ben", tmp_path)]
    for device in started:
        device.start()
    yield started
    for device in started:
        device.network.stop()


def test_two_devices_sync_and_transfer_a_file(devices, tmp_path):
    a, b = devices
    group = a.store.create_group(a.key, "Trip", "EUR")
    a.network.groups_changed()
    a.add(group, "before")
    b.store.join(b.key, a.store.info(group).invite())
    b.network.groups_changed()

    b.network.connect_to_peer(a.address)
    assert _wait_for(lambda: a.titles(group) == b.titles(group) == {"before"})
    assert _wait_for(lambda: b.connect_errors() == [""])
    assert _wait_for(lambda: b.network.status(group).peers)
    assert b.network.status(group).peers[0][1] == a.me

    source = tmp_path / "bill.pdf"
    source.write_bytes(b"%PDF-" + bytes(600_000))
    file = a.files.add(source)
    a.add(group, "with file", (file,))
    assert _wait_for(lambda: b.files.has(file.hash))
    assert b.titles(group) == {"before", "with file"}


@pytest.mark.parametrize("dialer_stops", [True, False])
def test_stopped_device_is_noticed(devices, dialer_stops):
    a, b = devices
    group = a.store.create_group(a.key, "Trip", "EUR")
    b.store.join(b.key, a.store.info(group).invite())
    for device in devices:
        device.network.groups_changed()
    b.network.connect_to_peer(a.address)
    assert _wait_for(lambda: a.network.status(group).peers and b.network.status(group).peers)
    stopping, staying = (b, a) if dialer_stops else (a, b)
    stopping.network.stop()
    assert _wait_for(lambda: not staying.network.status(group).peers, timeout=5)


def test_connect_by_ip_and_port_only_and_after_a_restart(devices):
    a, b = devices
    group = a.store.create_group(a.key, "Trip", "EUR")
    b.store.join(b.key, a.store.info(group).invite())
    for device in devices:
        device.network.groups_changed()
    b.network.connect_to_peer(f"127.0.0.1:{a.network.port}")
    assert _wait_for(lambda: b.network.status(group).peers)

    # Same key and port: b finds the restarted device on its own
    old, old_id = a.network, a.network.peer_id
    old.stop()
    assert _wait_for(lambda: not b.network.status(group).peers)
    a.network = Network(
        a.store,
        a.key,
        a.network_key,
        a.events.append,
        port=old.port,
        lan_discovery=False,
        local_only=True,
    )
    a.network.start()
    assert _wait_for(lambda: b.network.status(group).peers, 20)
    assert a.network.peer_id == old_id


def test_connect_errors_are_reported(devices):
    _, b = devices
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        closed_port = sock.getsockname()[1]
    b.network.connect_to_peer(f"127.0.0.1:{closed_port}")
    b.network.connect_to_peer(b.address)
    b.network.connect_to_peer("nonsense")
    assert _wait_for(lambda: len(b.connect_errors()) == 3, 20)
    assert all(b.connect_errors())


def test_devices_without_a_common_group_learn_nothing(devices):
    a, b = devices
    a.store.create_group(a.key, "Trip", "EUR")
    b.store.create_group(b.key, "Trip", "EUR")
    for device in devices:
        device.network.groups_changed()
    b.network.connect_to_peer(a.address)
    assert _wait_for(lambda: b.connect_errors() == [""])
    time.sleep(2)
    for device in devices:
        for info in device.store.groups():
            assert device.network.status(info.id).peers == ()
            assert len(device.store.state(info.id).members()) == 1
