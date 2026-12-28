# Copyright 2025 ecki
# SPDX-License-Identifier: Apache-2.0

"""The network node, mostly with real nodes on the loopback interface (no mDNS,
nothing leaves the machine)."""

import socket
import threading
import time
from typing import Any

import pytest
import trio

from splitp2p import discovery, network, relay
from splitp2p.attachments import FileStore
from splitp2p.crypto import generate_private_key, public_key
from splitp2p.network import ConnectResult, Network
from splitp2p.records import Expense, Share
from splitp2p.storage import Store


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

    def start(self, internet: bool = False) -> None:
        self.network = Network(
            self.store,
            self.key,
            self.network_key,
            self.events.append,
            files=self.files,
            internet_discovery=internet,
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


def test_libp2p_makes_no_connections_on_its_own(devices):
    a, _ = devices
    assert not a.network._host.get_network().auto_connector._started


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


# ---------------------------------------------------------------------------
# Relays
# ---------------------------------------------------------------------------


class RelayNode:
    """A node like the public ones, on the loopback interface."""

    def __init__(self, data_limit: int) -> None:
        self.address = ""
        self.peer_id: Any = None
        self._limit = data_limit
        self._token: Any = None
        self._scope: Any = None
        self._thread = threading.Thread(target=lambda: trio.run(self._main), daemon=True)

    def start(self) -> None:
        self._thread.start()
        assert _wait_for(lambda: self.address)

    def stop(self) -> None:
        if self._thread.is_alive():
            self._token.run_sync_soon(self._scope.cancel)
            self._thread.join(5)

    async def _main(self) -> None:
        from libp2p import new_host
        from libp2p.crypto.ed25519 import create_new_key_pair
        from libp2p.relay.circuit_v2.protocol import CircuitV2Protocol
        from libp2p.relay.circuit_v2.resources import RelayLimits
        from libp2p.tools.anyio_service import background_trio_service

        port = network.pick_port(0)
        addresses = network._build_listen_addrs(port, True)
        host = new_host(key_pair=create_new_key_pair(), listen_addrs=addresses)
        limits = RelayLimits(120, self._limit, max_circuit_conns=8, max_reservations=8)
        self._token = trio.lowlevel.current_trio_token()
        with trio.CancelScope() as self._scope:
            service = CircuitV2Protocol(host, limits, allow_hop=True)
            async with host.run(addresses), background_trio_service(service):
                self.peer_id = host.get_id()
                self.address = f"/ip4/127.0.0.1/tcp/{port}"
                await trio.sleep_forever()


@pytest.fixture
def relay_node():
    node = RelayNode(data_limit=10_000_000)
    node.start()
    yield node
    node.stop()


@pytest.fixture
def meeting_point(relay_node, monkeypatch):
    """Replaces the public DHT: everyone finds the relay and each other's circuits."""
    from libp2p.peer.peerinfo import PeerInfo
    from multiaddr import Multiaddr

    known: dict[Any, Any] = {}

    class FakeDiscovery:
        def __init__(self, host, port, relays, keys, on_peer, is_alone) -> None:
            self.host, self.relays, self.on_peer = host, relays, on_peer
            self.dialed = {relay_node.peer_id}

        async def run(self) -> None:
            await self.host.connect(PeerInfo(relay_node.peer_id, [Multiaddr(relay_node.address)]))
            while True:
                await self.relays.reserve(self.dialed)
                known[self.host.get_id()] = self.relays.addresses()
                for peer, addresses in known.items():
                    if peer != self.host.get_id() and addresses:
                        self.on_peer(PeerInfo(peer, addresses))
                await trio.sleep(0.3)

    monkeypatch.setattr(discovery, "InternetDiscovery", FakeDiscovery)
    return known


@pytest.fixture
def distant_devices(meeting_point, tmp_path):
    a, b = Device("Anna", tmp_path), Device("Ben", tmp_path)
    group = a.store.create_group(a.key, "Trip", "EUR")
    b.store.join(b.key, a.store.info(group).invite())
    for device in (a, b):
        device.start(internet=True)
    yield a, b, group
    for device in (a, b):
        device.network.stop()


def _file_from(device, tmp_path):
    source = tmp_path / "bill.pdf"
    source.write_bytes(b"%PDF-" + bytes(600_000))
    return device.files.add(source)


def test_records_but_no_files_pass_a_relay(monkeypatch, distant_devices, tmp_path):
    async def stay_relayed(self, peer_id):
        return False

    from libp2p.relay.circuit_v2.dcutr import DCUtRProtocol

    monkeypatch.setattr(DCUtRProtocol, "initiate_hole_punch", stay_relayed)
    a, b, group = distant_devices
    file = _file_from(a, tmp_path)
    a.add(group, "with file", (file,))
    assert _wait_for(lambda: b.titles(group) == {"with file"}, 20)
    b.add(group, "back")
    assert _wait_for(lambda: a.titles(group) == {"with file", "back"})
    time.sleep(3)
    for device in (a, b):
        status = device.network.status(group)
        assert (len(status.peers), status.relayed) == (1, 1)
    assert b.files.received(file.hash) == 0
    assert not b.files.has(file.hash)


def test_relayed_connection_is_replaced_by_a_direct_one(distant_devices, tmp_path):
    a, b, group = distant_devices
    file = _file_from(a, tmp_path)
    a.add(group, "with file", (file,))
    for device in (a, b):
        assert _wait_for(lambda d=device: d.network.status(group).peers, 20)
    assert _wait_for(lambda: b.files.has(file.hash), 30)

    def connections(device, other):
        peers = device.network._host.get_network().get_connections_map()
        return [c for p, cs in peers.items() if str(p) == other.network.peer_id for c in cs]

    def only_direct():
        both = [connections(a, b), connections(b, a)]
        return all(both) and not any(relay.is_relayed(c) for cs in both for c in cs)

    assert _wait_for(only_direct, 20)
    assert a.network.status(group).relayed == b.network.status(group).relayed == 0


def test_lost_relay_is_noticed(relay_node, distant_devices, meeting_point):
    a, _, _ = distant_devices
    assert _wait_for(lambda: a.network._relays.reserved == [relay_node.peer_id])
    relay_node.stop()
    assert _wait_for(lambda: not a.network._relays.reserved, 30)
    assert a.network._relays.changed
