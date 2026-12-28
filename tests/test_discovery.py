import socket
from types import SimpleNamespace

import multiaddr
import trio
from libp2p.crypto.secp256k1 import create_new_key_pair
from libp2p.peer.id import ID
from libp2p.peer.peerinfo import PeerInfo

import discovery


def make_id() -> ID:
    return ID.from_pubkey(create_new_key_pair().public_key)


def addrs(*texts):
    return [multiaddr.Multiaddr(t) for t in texts]


def test_group_dht_key_is_a_multihash_depending_on_key_and_topic():
    key = discovery.group_dht_key(b"k" * 32, "t")
    assert len(key) == 34
    assert key[:2] == b"\x12\x20"
    assert key == discovery.group_dht_key(b"k" * 32, "t")
    assert key != discovery.group_dht_key(b"x" * 32, "t")
    assert key != discovery.group_dht_key(b"k" * 32, "t2")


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


def _service(peer_id: str, group_tag: bytes, *ips: str, port=8001):
    return SimpleNamespace(
        properties={b"id": peer_id.encode(), b"group": group_tag},
        port=port,
        addresses=[socket.inet_aton(ip) for ip in ips],
    )


def test_lan_discovery_reports_only_other_members_of_the_group():
    found: list[PeerInfo] = []
    own, other = str(make_id()), str(make_id())
    lan = discovery.LanDiscovery(own, 8000, "topic", found.append)
    tag = lan._group_tag

    lan.handle_service(None)
    lan.handle_service(_service(own, tag, "192.168.1.2"))
    lan.handle_service(_service(other, b"other-group", "192.168.1.3"))
    lan.handle_service(SimpleNamespace(properties={b"id": other.encode()}, port=1, addresses=[]))
    assert found == []

    lan.handle_service(_service(other, tag, "192.168.1.3", "10.8.0.2"))
    assert str(found[0].peer_id) == other
    assert [str(a) for a in found[0].addrs] == [
        "/ip4/192.168.1.3/tcp/8001",
        "/ip4/10.8.0.2/tcp/8001",
    ]


def test_lan_service_info_announces_all_lan_addresses(monkeypatch):
    monkeypatch.setattr(discovery, "lan_ipv4_addresses", lambda: ["192.168.1.2", "10.8.0.1"])
    info = discovery.LanDiscovery("id", 8003, "topic", lambda i: None)._service_info()
    assert info.port == 8003
    assert [socket.inet_ntoa(a) for a in info.addresses] == ["192.168.1.2", "10.8.0.1"]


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
    key = discovery.group_dht_key(b"k" * 32, "t")
    dht = FakeDht(key)
    host = SimpleNamespace(get_id=make_id)
    lookup = discovery.InternetDiscovery.__new__(discovery.InternetDiscovery)
    lookup._host = host  # type: ignore[assignment]
    lookup._key = key
    lookup._dialed = set()
    lookup._routing = SimpleNamespace(_query_peer_for_closest=dht.closest)  # type: ignore[assignment]
    monkeypatch.setattr(lookup, "_use_dialable_addrs", lambda p: True)
    ranked = sorted(dht.nodes, key=lambda p: discovery.dht_distance(key, p))
    start = [p for p in reversed(ranked) if p not in dht.dead][:2]

    result = trio.run(lookup._closest_nodes, start)

    assert result == [p for p in ranked if p not in dht.dead][: discovery.DHT_CLOSEST]
    assert len(dht.asked) == len(set(dht.asked))
