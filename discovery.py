# Copyright [2025] [ecki]
# SPDX-License-Identifier: Apache-2.0

"""
Peer discovery — finds the other members of a group.

LanDiscovery       mDNS on the local network. Always on.
InternetDiscovery  public IPFS DHT. Opt-in: it publishes this device's IP
                   address (under a key only group members can compute) and
                   asks the router to open a port via UPnP.

Two parts of py-libp2p 0.6 are deliberately not used:
  - Its mDNS service announces only the address of the default route, which is
    the wrong one while a VPN is active.
  - Its DHT lookup compares the unhashed key with hashed peer ids, so it ends
    up at the wrong nodes of the public DHT. Only its message exchange is used.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import logging
import secrets
import socket
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any, cast

import multiaddr
import trio

if TYPE_CHECKING:
    from libp2p.abc import IHost
    from libp2p.peer.id import ID
    from libp2p.peer.peerinfo import PeerInfo

logger = logging.getLogger(__name__)

MDNS_SERVICE_TYPE = "_p2p._udp.local."

IPFS_BOOTSTRAP = [
    "/dnsaddr/bootstrap.libp2p.io/p2p/QmNnooDu7bfjPFoTZYxMNLWUQJyrVwtbZg5gBMjTezGAJN",
    "/dnsaddr/bootstrap.libp2p.io/p2p/QmQCU2EcMqAqQPR2i9bChDtGNJchTbq5TbXJJ16u19uLTa",
    "/dnsaddr/bootstrap.libp2p.io/p2p/QmbLHAnMoJPWSCR5Zhtx6BHJX9KiKNN6tpvbUcqanj75Nb",
    "/dnsaddr/bootstrap.libp2p.io/p2p/QmcZf59bWwK5XFi76CZX8cbJ4BhTzzA3gU1ZjYZcYW3dwt",
]

DHT_CLOSEST = 20  # Kademlia's k: how many nodes store a record
DHT_PARALLEL = 8
DHT_QUERY_TIMEOUT = 8
DHT_LOOKUP_TIMEOUT = 90
DHT_ANNOUNCE_TIMEOUT = 3  # the nodes never answer, so this only has to cover sending
RETRY_ALONE = 120  # seconds between lookups while no group member is connected
RETRY_CONNECTED = 15 * 60


# ---------------------------------------------------------------------------
# Addresses
# ---------------------------------------------------------------------------


def _interface_ips() -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    from libp2p.utils.address_validation import get_available_interfaces

    ips = []
    for addr in get_available_interfaces(0):
        proto = addr.protocols()[0].name
        ip = ipaddress.ip_address(str(addr.value_for_protocol(proto)))
        if not (ip.is_loopback or ip.is_link_local or ip.is_unspecified):
            ips.append(ip)
    return ips


def lan_ipv4_addresses() -> list[str]:
    """This device's private IPv4 addresses, typical home networks first."""
    ips = [ip for ip in _interface_ips() if ip.version == 4 and ip.is_private]
    return [str(ip) for ip in sorted(ips, key=lambda ip: not str(ip).startswith("192.168."))]


def public_addresses(port: int) -> list[multiaddr.Multiaddr]:
    """Addresses of this device that are reachable without a router in between."""
    return [
        multiaddr.Multiaddr(f"/ip{ip.version}/{ip}/tcp/{port}")
        for ip in _interface_ips()
        if ip.is_global
    ]


def dialable(addrs: Iterable[multiaddr.Multiaddr]) -> list[multiaddr.Multiaddr]:
    """
    Keeps plain TCP on public IPs: the only transport we speak, and never a
    local address that a stranger in the DHT wants us to connect to.
    """
    result = []
    for addr in addrs:
        try:
            names = [p.name for p in addr.protocols()]
        except Exception:
            continue  # transport unknown to py-multiaddr, e.g. webrtc-direct
        if names[:2] not in (["ip4", "tcp"], ["ip6", "tcp"]) or names[2:] not in ([], ["p2p"]):
            continue
        ip = addr.value_for_protocol(names[0])
        if ipaddress.ip_address(str(ip)).is_global:
            port = addr.value_for_protocol("tcp")
            result.append(multiaddr.Multiaddr(f"/{names[0]}/{ip}/tcp/{port}"))
    return result


# ---------------------------------------------------------------------------
# Local network
# ---------------------------------------------------------------------------


class LanDiscovery:
    """
    Announces this device via mDNS and reports others in the same group.

    start() and stop() block; on_peer is called from a zeroconf thread.
    """

    def __init__(
        self, peer_id: str, port: int, topic: str, on_peer: Callable[[PeerInfo], None]
    ) -> None:
        self._peer_id = peer_id
        self._port = port
        self._group_tag = hashlib.sha256(topic.encode()).hexdigest()[:16].encode()
        self._on_peer = on_peer
        self._zeroconf: Any = None

    def _service_info(self):
        from zeroconf import ServiceInfo

        name = secrets.token_hex(16)
        return ServiceInfo(
            MDNS_SERVICE_TYPE,
            f"{name}.{MDNS_SERVICE_TYPE}",
            port=self._port,
            properties={b"id": self._peer_id.encode(), b"group": self._group_tag},
            server=f"{name}.local.",
            addresses=[socket.inet_aton(ip) for ip in lan_ipv4_addresses()],
        )

    def handle_service(self, info) -> None:
        """Reports the announced peer if it is in our group."""
        from libp2p.peer.id import ID
        from libp2p.peer.peerinfo import PeerInfo

        props = info.properties if info else {}
        peer_id = (props.get(b"id") or b"").decode(errors="replace")
        if not peer_id or peer_id == self._peer_id or props.get(b"group") != self._group_tag:
            return
        addrs = [
            multiaddr.Multiaddr(f"/ip4/{socket.inet_ntoa(a)}/tcp/{info.port}")
            for a in info.addresses
        ]
        self._on_peer(PeerInfo(ID.from_base58(peer_id), addrs))

    def start(self) -> None:
        from zeroconf import ServiceBrowser, ServiceListener, Zeroconf

        outer = self

        class Listener(ServiceListener):
            def add_service(self, zc, type_, name) -> None:
                try:
                    outer.handle_service(zc.get_service_info(type_, name, timeout=5000))
                except Exception as e:
                    logger.debug("Ignoring mDNS service %s: %s", name, e)

            update_service = add_service

            def remove_service(self, zc, type_, name) -> None:
                pass  # lost connections are noticed by the peer poll loop

        self._zeroconf = Zeroconf()
        self._zeroconf.register_service(self._service_info())
        ServiceBrowser(self._zeroconf, MDNS_SERVICE_TYPE, listener=Listener())
        logger.info("mDNS discovery started on port %d", self._port)

    def stop(self) -> None:
        if self._zeroconf:
            self._zeroconf.unregister_all_services()
            self._zeroconf.close()
            self._zeroconf = None


# ---------------------------------------------------------------------------
# Internet
# ---------------------------------------------------------------------------


def group_dht_key(group_key: bytes, topic: str) -> bytes:
    """
    DHT key (SHA-256 multihash) under which the group's devices meet.

    Derived from the secret group key, not just the topic: outsiders can
    neither look up the members' IP addresses nor tell which group it is.
    """
    digest = hmac.new(group_key, b"splitp2p-dht-v1|" + topic.encode(), hashlib.sha256).digest()
    return b"\x12\x20" + digest


def dht_distance(key: bytes, peer_id: ID) -> int:
    """Kademlia XOR distance; both sides hashed, as in the public DHT."""
    a = hashlib.sha256(key).digest()
    b = hashlib.sha256(peer_id.to_bytes()).digest()
    return int.from_bytes(a, "big") ^ int.from_bytes(b, "big")


class _AdvertisingHost:
    """The host as DHT nodes should see it: with reachable addresses instead
    of the listen address (0.0.0.0)."""

    def __init__(self, host: IHost, addrs: list[multiaddr.Multiaddr]) -> None:
        self._host = host
        self.advertised = addrs

    def __getattr__(self, name: str) -> Any:
        return getattr(self._host, name)

    def get_addrs(self) -> list[multiaddr.Multiaddr]:
        return self.advertised


class InternetDiscovery:
    """Meets the other group members in the public IPFS DHT (as a pure client)."""

    def __init__(
        self,
        host: IHost,
        port: int,
        key: bytes,
        on_peer: Callable[[PeerInfo], None],
        is_alone: Callable[[], bool],
    ) -> None:
        from libp2p.kad_dht.peer_routing import PeerRouting
        from libp2p.kad_dht.provider_store import ProviderStore
        from libp2p.kad_dht.routing_table import RoutingTable

        self._host = host
        self._port = port
        self._key = key
        self._on_peer = on_peer
        self._is_alone = is_alone
        self._seen_by_dht = cast(Any, _AdvertisingHost(host, []))
        self._routing = PeerRouting(
            self._seen_by_dht, RoutingTable(host.get_id(), self._seen_by_dht)
        )
        self._providers = ProviderStore(self._seen_by_dht, self._routing)
        self._dialed: set[ID] = set()  # DHT nodes we connected to in this round

    async def run(self) -> None:
        upnp = None
        try:
            upnp = await self._open_router_port()
            while True:
                try:
                    await self.meet()
                except Exception as e:
                    logger.warning("Internet discovery failed: %s", e)
                # Look again soon while alone, otherwise just stay findable
                for _ in range(RETRY_CONNECTED // RETRY_ALONE):
                    await trio.sleep(RETRY_ALONE)
                    if self._is_alone():
                        break
        finally:
            if upnp:
                with trio.CancelScope(deadline=trio.current_time() + 5, shield=True):
                    await upnp.remove_port_mapping(self._port)

    async def _open_router_port(self):
        """Asks the router via UPnP. Returns the manager if a port was opened."""
        from libp2p.discovery.upnp.upnp import UpnpManager

        addrs = public_addresses(self._port)
        upnp = None
        try:
            manager = UpnpManager()
            if await manager.discover() and await manager.add_port_mapping(self._port):
                upnp = manager
                ip = ipaddress.ip_address(manager.get_external_ip() or "0.0.0.0")
                if ip.is_global:
                    addrs.append(multiaddr.Multiaddr(f"/ip{ip.version}/{ip}/tcp/{self._port}"))
        except Exception as e:
            logger.info("UPnP not available: %s", e)
        self._seen_by_dht.advertised = addrs
        if addrs:
            logger.info("Reachable from the internet at: %s", ", ".join(map(str, addrs)))
        else:
            logger.warning(
                "This device has no public address, so others can't connect to it over the "
                "internet. It can still connect to members that do have one."
            )
        return upnp

    async def meet(self) -> list[PeerInfo]:
        """One round: find the DHT nodes for our key, ask them who else is
        there, and leave our own address."""
        self._dialed.clear()
        try:
            start = await self._bootstrap()
            if not start:
                logger.warning("Internet discovery: no DHT node reachable")
                return []
            nodes = await self._closest_nodes(start)
            found: dict[ID, PeerInfo] = {}
            await self._for_each(nodes, lambda n: self._ask_for_members(n, found))
            for info in found.values():
                self._on_peer(info)
            if self._seen_by_dht.advertised:
                await self._for_each(nodes, self._announce_to, DHT_ANNOUNCE_TIMEOUT)
            logger.info("Internet discovery: %d nodes, %d members found", len(nodes), len(found))
            return list(found.values())
        finally:
            with trio.CancelScope(deadline=trio.current_time() + 5, shield=True):
                await self._for_each(list(self._dialed), self._host.disconnect)

    @staticmethod
    async def _for_each(items: list, fn: Callable, timeout: float = DHT_QUERY_TIMEOUT) -> None:
        limit = trio.CapacityLimiter(DHT_PARALLEL)

        async def one(item) -> None:
            async with limit:
                with trio.move_on_after(timeout):
                    try:
                        await fn(item)
                    except Exception as e:
                        logger.debug("DHT request failed: %s", e)

        async with trio.open_nursery() as nursery:
            for item in items:
                nursery.start_soon(one, item)

    async def _bootstrap(self) -> list[ID]:
        from libp2p.peer.id import ID
        from libp2p.peer.peerinfo import PeerInfo
        from multiaddr.resolvers import DNSResolver

        connected: list[ID] = []

        async def connect(text: str) -> None:
            addr = multiaddr.Multiaddr(text)
            peer_id = ID.from_base58(str(addr.value_for_protocol("p2p")))
            addrs = dialable(await DNSResolver().resolve(addr))
            self._dialed.add(peer_id)
            await self._host.connect(PeerInfo(peer_id, addrs))
            connected.append(peer_id)

        await self._for_each(IPFS_BOOTSTRAP, connect, timeout=15)
        return connected

    def _use_dialable_addrs(self, peer_id: ID) -> bool:
        store = self._host.get_peerstore()
        addrs = dialable(store.addrs(peer_id))
        store.clear_addrs(peer_id)
        if addrs:
            store.add_addrs(peer_id, addrs[:3], 3600)
        return bool(addrs)

    async def _closest_nodes(self, start: list[ID]) -> list[ID]:
        """Iterative Kademlia lookup of the nodes closest to our key."""
        candidates = set(start)
        answered: set[ID] = set()
        asked: set[ID] = {self._host.get_id()}

        async def ask(peer_id: ID) -> None:
            if peer_id not in start and not self._use_dialable_addrs(peer_id):
                return
            self._dialed.add(peer_id)
            closer = await self._routing._query_peer_for_closest(peer_id, self._key)
            if closer:
                answered.add(peer_id)
                candidates.update(closer)

        with trio.move_on_after(DHT_LOOKUP_TIMEOUT):
            while True:
                # Nodes that didn't answer make room for the next closest ones
                alive = [p for p in candidates if p in answered or p not in asked]
                alive.sort(key=lambda p: dht_distance(self._key, p))
                batch = [p for p in alive[:DHT_CLOSEST] if p not in asked][:DHT_PARALLEL]
                if not batch:
                    break
                asked.update(batch)
                await self._for_each(batch, ask)
        return sorted(answered, key=lambda p: dht_distance(self._key, p))[:DHT_CLOSEST]

    async def _ask_for_members(self, node: ID, found: dict[ID, PeerInfo]) -> None:
        from libp2p.peer.peerinfo import PeerInfo

        for info in await self._providers._get_providers_from_peer(node, self._key):
            addrs = dialable(info.addrs)
            if addrs and info.peer_id != self._host.get_id():
                found[info.peer_id] = PeerInfo(info.peer_id, addrs)

    async def _announce_to(self, node: ID) -> None:
        # The return value is useless: nodes of the public DHT don't acknowledge
        await self._providers._send_add_provider(node, self._key)
