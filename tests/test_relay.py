# Copyright 2025 ecki
# SPDX-License-Identifier: Apache-2.0

from types import SimpleNamespace
from typing import Any

import multiaddr
import pytest
from libp2p.crypto.ed25519 import create_new_key_pair
from libp2p.peer.id import ID

from splitp2p import relay
from splitp2p.discovery import dialable

RELAY = ID.from_pubkey(create_new_key_pair().public_key)
OTHER = ID.from_pubkey(create_new_key_pair().public_key)


def test_relay_of_a_circuit_address():
    base = multiaddr.Multiaddr("/ip4/8.8.8.8/tcp/4001")
    circuit = relay.circuit_address(base, RELAY)
    assert str(circuit) == f"/ip4/8.8.8.8/tcp/4001/p2p/{RELAY}/p2p-circuit"
    assert relay.relay_of(circuit) == (base, RELAY)
    assert relay.relay_of(multiaddr.Multiaddr(f"{circuit}/p2p/{OTHER}")) == (base, RELAY)
    assert relay.is_circuit(circuit) and not relay.is_circuit(base)


@pytest.mark.parametrize(
    "text",
    [
        "/ip4/8.8.8.8/tcp/4001",
        f"/ip4/8.8.8.8/tcp/4001/p2p/{RELAY}",
        f"/p2p/{RELAY}/p2p-circuit",
        "/ip4/8.8.8.8/tcp/4001/p2p-circuit",
        f"/ip4/8.8.8.8/tcp/4001/p2p/{RELAY}/p2p-circuit/p2p/{OTHER}/p2p-circuit",
    ],
)
def test_not_a_usable_circuit_address(text):
    assert relay.relay_of(multiaddr.Multiaddr(text)) is None


def test_only_circuits_through_public_tcp_relays_are_usable():
    texts = [
        f"/ip4/8.8.8.8/tcp/4001/p2p/{RELAY}/p2p-circuit/p2p/{OTHER}",
        f"/ip4/192.168.1.1/tcp/80/p2p/{RELAY}/p2p-circuit",
        f"/ip4/8.8.8.8/udp/4001/quic-v1/p2p/{RELAY}/p2p-circuit",
        "/ip4/8.8.8.8/tcp/4001",
    ]
    result = relay.usable_circuits([multiaddr.Multiaddr(t) for t in texts], dialable)
    assert [str(a) for a in result] == [f"/ip4/8.8.8.8/tcp/4001/p2p/{RELAY}/p2p-circuit"]


def test_hole_punching_starts_from_the_listener_of_the_same_ip_version():
    listeners = [multiaddr.Multiaddr(t) for t in ("/ip6/::/tcp/8000", "/ip4/0.0.0.0/tcp/8000")]
    host: Any = SimpleNamespace(get_transport_addrs=lambda: listeners)
    assert relay._listen_source(host, "ip4") == ("0.0.0.0", 8000)
    assert relay._listen_source(host, "ip6") == ("::", 8000)
    host.get_transport_addrs = lambda: listeners[1:]
    assert relay._listen_source(host, "ip6") is None
