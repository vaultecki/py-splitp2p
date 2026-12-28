# Copyright 2025 ecki
# SPDX-License-Identifier: Apache-2.0

import random
import struct
from types import SimpleNamespace

import multiaddr
import trio
from libp2p.crypto.secp256k1 import create_new_key_pair
from libp2p.peer.id import ID
from libp2p.peer.peerinfo import PeerInfo

from splitp2p import discovery
from splitp2p.crypto import GroupKeys


def make_id() -> ID:
    return ID.from_pubkey(create_new_key_pair().public_key)


def addrs(*texts):
    return [multiaddr.Multiaddr(t) for t in texts]


def test_dialable_keeps_only_tcp_on_public_ips():
    peer = make_id()
    candidates = addrs(
        f"/ip4/8.8.8.8/tcp/4001/p2p/{peer}",
        "/ip6/2606:4700::1/tcp/4001",
        "/ip4/192.168.1.1/tcp/80",
        "/ip4/127.0.0.1/tcp/80",
        "/ip4/8.8.8.8/udp/4001/quic-v1",
        "/dns4/example.org/tcp/4001",
    )
    # 8.8.8.8, UDP 4001, protocol 280 (webrtc-direct), which py-multiaddr doesn't know
    candidates.append(multiaddr.Multiaddr(b"\x04\x08\x08\x08\x08\x91\x02\x0f\xa1\x98\x02"))
    result = discovery.dialable(candidates)
    assert [str(a) for a in result] == ["/ip4/8.8.8.8/tcp/4001", "/ip6/2606:4700::1/tcp/4001"]


def test_mdns_packets_can_be_read_again():
    query = discovery.mdns_query()
    assert discovery.is_mdns_query(query)
    assert discovery.mdns_addresses(query) == []
    addresses = ["/ip4/192.168.1.2/tcp/4001/p2p/abc", "/ip4/10.0.0.1/tcp/4001/p2p/abc"]
    response = discovery.mdns_response([*addresses, "x" * 300])
    assert not discovery.is_mdns_query(response)
    assert discovery.mdns_addresses(response) == addresses


def test_mdns_survives_garbage():
    packets = [discovery.mdns_query(), discovery.mdns_response(["/ip4/1.2.3.4/tcp/1"])]
    rng = random.Random(1)
    for packet in packets:
        for end in range(len(packet)):
            discovery.is_mdns_query(packet[:end])
            discovery.mdns_addresses(packet[:end])
        for _ in range(2_000):
            broken = bytearray(packet)
            for _ in range(3):
                broken[rng.randrange(len(broken))] = rng.randrange(256)
            discovery.is_mdns_query(bytes(broken))
            discovery.mdns_addresses(bytes(broken))
    # A name that points to itself
    loop = struct.pack(">6H", 0, 0, 1, 0, 0, 0) + b"\xc0\x0c" + bytes(4)
    assert not discovery.is_mdns_query(loop)


def test_mdns_query_for_another_service_is_ignored():
    name = discovery._encode_name(["_ipp", "_tcp", "local"])
    packet = struct.pack(">6H", 0, 0, 1, 0, 0, 0) + name + struct.pack(">2H", 12, 1)
    assert not discovery.is_mdns_query(packet)


def test_lan_discovery_reports_others_at_the_address_they_sent_from():
    found: list[PeerInfo] = []
    own, other = str(make_id()), str(make_id())
    lan = discovery.LanDiscovery(own, 8000, found.append)
    lan.handle_response(discovery.mdns_response([f"/ip4/10.0.0.1/tcp/1/p2p/{own}"]), "10.0.0.1")
    lan.handle_response(discovery.mdns_response(["nonsense", "/ip4/1.2.3.4/tcp/1"]), "10.0.0.1")
    assert found == []
    response = discovery.mdns_response(
        [
            f"/ip4/172.17.0.1/tcp/8001/p2p/{other}",
            f"/ip4/172.17.0.1/udp/8001/quic-v1/p2p/{other}",
            f"/ip6/fe80::1/tcp/8001/p2p/{other}",
        ]
    )
    lan.handle_response(response, "192.168.1.3")
    assert str(found[0].peer_id) == other
    assert [str(a) for a in found[0].addrs] == ["/ip4/192.168.1.3/tcp/8001"]


class FakeDht:
    """100 DHT nodes, each knowing only a few others; some never answer."""

    def __init__(self, key: bytes):
        self.key = key
        self.nodes = [make_id() for _ in range(100)]
        self.dead = set(self.nodes[::7])
        self.asked: list[ID] = []

    async def closest(self, peer: ID, key: bytes) -> list[ID]:
        self.asked.append(peer)
        if peer in self.dead:
            raise ConnectionError
        ranked = sorted(self.nodes, key=lambda p: discovery.dht_distance(key, p))
        # Like real nodes: some closer ones than itself, never the final answer at once
        i = ranked.index(peer)
        return ranked[max(0, i // 2 - 5) : i // 2 + 15]


def test_dht_lookup_finds_the_closest_living_nodes(monkeypatch):
    key = GroupKeys(b"k" * 32, "EUR").dht_multihash(20_000)
    dht = FakeDht(key)
    host = SimpleNamespace(get_id=make_id)
    lookup = discovery.InternetDiscovery.__new__(discovery.InternetDiscovery)
    lookup._host = host  # type: ignore[assignment]
    lookup.dialed = set()
    lookup._routing = SimpleNamespace(_query_peer_for_closest=dht.closest)  # type: ignore[assignment]
    monkeypatch.setattr(lookup, "_use_dialable_addrs", lambda p: True)
    ranked = sorted(dht.nodes, key=lambda p: discovery.dht_distance(key, p))
    start = [p for p in reversed(ranked) if p not in dht.dead][:2]

    result = trio.run(lookup._closest_nodes, key, start)

    assert result == [p for p in ranked if p not in dht.dead][: discovery.DHT_CLOSEST]
    assert len(dht.asked) == len(set(dht.asked))
