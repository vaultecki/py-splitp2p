# Copyright 2025 ecki
# SPDX-License-Identifier: Apache-2.0

"""
Peer discovery — finds the other members of a group.

LanDiscovery       mDNS on the local network. Always on.
InternetDiscovery  public IPFS DHT. Opt-in: it publishes this device's IP
                   address (under a key only group members can compute),
                   asks the router to open a port via UPnP, and looks for
                   relays among the DHT nodes (see relay.py).

Two parts of py-libp2p 0.8 are deliberately not used:
  - Its mDNS service announces only the address of the default route, which is
    the wrong one while a VPN is active.
  - Its DHT service, which runs all the time. We only need a lookup now and then,
    so just its message exchange is used.
"""

from __future__ import annotations

import hashlib
import ipaddress
import itertools
import logging
import secrets
import socket
import struct
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any, cast

import multiaddr
import trio

from splitp2p.relay import usable_circuits

if TYPE_CHECKING:
    from libp2p.abc import IHost
    from libp2p.peer.id import ID
    from libp2p.peer.peerinfo import PeerInfo

    from splitp2p.relay import Relays

logger = logging.getLogger(__name__)

IPFS_BOOTSTRAP = [
    "/dnsaddr/bootstrap.libp2p.io/p2p/QmNnooDu7bfjPFoTZYxMNLWUQJyrVwtbZg5gBMjTezGAJN",
    "/dnsaddr/bootstrap.libp2p.io/p2p/QmQCU2EcMqAqQPR2i9bChDtGNJchTbq5TbXJJ16u19uLTa",
    "/dnsaddr/bootstrap.libp2p.io/p2p/QmbLHAnMoJPWSCR5Zhtx6BHJX9KiKNN6tpvbUcqanj75Nb",
    "/dnsaddr/bootstrap.libp2p.io/p2p/QmcZf59bWwK5XFi76CZX8cbJ4BhTzzA3gU1ZjYZcYW3dwt",
]

DHT_CLOSEST = 20  # Kademlia's k: how many nodes store a record
DHT_PARALLEL = 8
DHT_QUERY_TIMEOUT = 6
DHT_PARALLEL_KEYS = 3
DHT_LOOKUP_TIMEOUT = 90
DHT_ANNOUNCE_TIMEOUT = 3  # the nodes never answer, so this only has to cover sending
# Seconds between lookups while no group member is connected. The first ones follow
# quickly, since two devices started together miss each other in the first round.
RETRY_ALONE = (20, 40, 60, 120)
RETRY_CONNECTED = 15 * 60
MAX_MEMBER_ADDRESSES = 6  # of each kind; anyone may leave something in the DHT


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


def dialable(
    addrs: Iterable[multiaddr.Multiaddr], *, public_only: bool = True
) -> list[multiaddr.Multiaddr]:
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
        if ipaddress.ip_address(str(ip)).is_global or not public_only:
            port = addr.value_for_protocol("tcp")
            result.append(multiaddr.Multiaddr(f"/{names[0]}/{ip}/tcp/{port}"))
    return result


# ---------------------------------------------------------------------------
# Local network
# ---------------------------------------------------------------------------

MDNS_ADDR = ("224.0.0.251", 5353)
MDNS_TTL = 360  # seconds
_SERVICE = ("_p2p", "_udp", "local")
_PTR, _TXT = 12, 16
_CLASS_IN = 1
_RESPONSE = 0x8400  # flags: an authoritative answer


def _encode_name(labels: Iterable[str]) -> bytes:
    return b"".join(bytes([len(x)]) + x.encode() for x in labels) + b"\0"


def _decode_name(packet: bytes, pos: int) -> tuple[tuple[str, ...], int]:
    """The labels of a name, and where the data after it starts."""
    labels: list[str] = []
    end = None
    for _ in range(128):  # pointers may form a circle
        length = packet[pos]
        if length >= 0xC0:
            end = end or pos + 2
            pos = (length & 0x3F) << 8 | packet[pos + 1]
        elif length:
            labels.append(packet[pos + 1 : pos + 1 + length].decode(errors="replace").lower())
            pos += 1 + length
        else:
            return tuple(labels), end or pos + 1
    raise ValueError("endless name")


def mdns_query() -> bytes:
    return (
        struct.pack(">6H", 0, 0, 1, 0, 0, 0)
        + _encode_name(_SERVICE)
        + struct.pack(">2H", _PTR, _CLASS_IN)
    )


def mdns_response(addresses: Iterable[str]) -> bytes:
    """
    Like rust-libp2p: a random name, and one TXT record per full address. The
    peer id is all that others in the network learn; no group, no name.
    """

    def record(name: bytes, kind: int, data: bytes) -> bytes:
        return name + struct.pack(">2HIH", kind, _CLASS_IN, MDNS_TTL, len(data)) + data

    name = _encode_name([secrets.token_hex(20)])
    texts = [f"dnsaddr={address}".encode() for address in addresses]
    texts = [t for t in texts if len(t) <= 255]
    return (
        struct.pack(">6H", 0, _RESPONSE, 0, 1, 0, len(texts))
        + record(_encode_name(_SERVICE), _PTR, name)
        + b"".join(record(name, _TXT, bytes([len(t)]) + t) for t in texts)
    )


def is_mdns_query(packet: bytes) -> bool:
    """Whether somebody is looking for libp2p devices."""
    try:
        _, flags, questions = struct.unpack_from(">3H", packet)
        pos = 12
        for _ in range(questions if not flags & 0x8000 else 0):
            name, pos = _decode_name(packet, pos)
            if name == _SERVICE and struct.unpack_from(">H", packet, pos)[0] in (_PTR, 255):
                return True
            pos += 4
    except (IndexError, ValueError, struct.error):
        pass
    return False


def mdns_addresses(packet: bytes) -> list[str]:
    """All addresses announced in a response."""
    found = []
    try:
        _, flags, questions, *counts = struct.unpack_from(">6H", packet)
        if not flags & 0x8000:
            return []
        pos = 12
        for _ in range(questions):
            pos = _decode_name(packet, pos)[1] + 4
        for _ in range(sum(counts)):
            pos = _decode_name(packet, pos)[1]
            kind, _, _, length = struct.unpack_from(">2HIH", packet, pos)
            pos += 10
            data = packet[pos : pos + length]
            pos += length
            while kind == _TXT and data:
                text, data = data[1 : 1 + data[0]], data[1 + data[0] :]
                if text.startswith(b"dnsaddr="):
                    found.append(text[8:].decode())
    except (IndexError, ValueError, struct.error):
        pass
    return found


class LanDiscovery:
    """
    Finds other devices in the local network the way rust-libp2p does it, so
    both versions of the app see each other. zeroconf can't be used, since
    these announcements lack the records it insists on.

    A device in the network can be anyone's. Whether it belongs to a common
    group shows only after connecting.
    """

    def __init__(self, peer_id: str, port: int, on_peer: Callable[[PeerInfo], None]) -> None:
        self._peer_id = peer_id
        self._port = port
        self._on_peer = on_peer
        self._last_answer = -1.0
        self._joined: set[str] = set()

    async def run(self) -> None:
        import trio.socket as ts

        with ts.socket(ts.AF_INET, ts.SOCK_DGRAM) as sock:
            # Other programs, such as Avahi, listen on this port, too
            sock.setsockopt(ts.SOL_SOCKET, ts.SO_REUSEADDR, 1)
            if hasattr(ts, "SO_REUSEPORT"):
                sock.setsockopt(ts.SOL_SOCKET, ts.SO_REUSEPORT, 1)
            await sock.bind(("0.0.0.0", MDNS_ADDR[1]))
            async with trio.open_nursery() as nursery:
                nursery.start_soon(self._listen, sock)
                delay = 1.0
                while True:
                    self._join(sock)
                    await self._send(lambda ip: mdns_query())
                    await trio.sleep(delay)
                    delay = min(delay * 2, 60)

    def _join(self, sock) -> None:
        """Again and again, since networks come and go."""
        ips = set(lan_ipv4_addresses())
        for ip in ips - self._joined:
            member = socket.inet_aton(MDNS_ADDR[0]) + socket.inet_aton(ip)
            try:
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, member)
            except OSError as e:
                logger.debug("No mDNS on %s: %s", ip, e)
        self._joined = ips

    async def _send(self, packet: Callable[[str], bytes]) -> None:
        """
        Through every interface, not only the one of the default route, which
        is the wrong one while a VPN is active.
        """
        for ip in lan_ipv4_addresses():
            with trio.socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                try:
                    await sock.bind((ip, 0))
                    sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(ip))
                    sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
                    await sock.sendto(packet(ip), MDNS_ADDR)
                except OSError as e:
                    logger.debug("Cannot send mDNS through %s: %s", ip, e)

    async def _listen(self, sock) -> None:
        while True:
            try:
                packet, (sender, _) = await sock.recvfrom(9000)
            except OSError as e:
                logger.debug("mDNS: %s", e)
                await trio.sleep(1)
                continue
            if is_mdns_query(packet):
                # Everybody hears the answer, so one per second is enough
                if trio.current_time() - self._last_answer >= 1:
                    self._last_answer = trio.current_time()
                    await self._send(
                        lambda ip: mdns_response(
                            [f"/ip4/{ip}/tcp/{self._port}/p2p/{self._peer_id}"]
                        )
                    )
            else:
                self.handle_response(packet, sender)

    def handle_response(self, packet: bytes, sender: str) -> None:
        from libp2p.peer.id import ID
        from libp2p.peer.peerinfo import PeerInfo

        found: dict[str, list[multiaddr.Multiaddr]] = {}
        for text in mdns_addresses(packet):
            try:
                addr = multiaddr.Multiaddr(text)
                names = [p.name for p in addr.protocols()]
                if names != ["ip4", "tcp", "p2p"]:
                    continue  # QUIC and IPv6, which the same device offers besides
                # The address it can really be reached at
                port = addr.value_for_protocol("tcp")
                local = multiaddr.Multiaddr(f"/ip4/{sender}/tcp/{port}")
                addrs = found.setdefault(str(addr.value_for_protocol("p2p")), [])
                if local not in addrs:
                    addrs.append(local)
            except Exception as e:
                logger.debug("Ignoring an mDNS address: %s", e)
        for peer_id, addrs in found.items():
            if peer_id != self._peer_id:
                try:
                    self._on_peer(PeerInfo(ID.from_base58(peer_id), addrs))
                except ValueError as e:
                    logger.debug("Ignoring an mDNS device: %s", e)


# ---------------------------------------------------------------------------
# Internet
# ---------------------------------------------------------------------------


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
        relays: Relays,
        keys: Callable[[], list[tuple[bytes, bool]]],
        on_peer: Callable[[PeerInfo], None],
        is_alone: Callable[[], bool],
    ) -> None:
        from libp2p.kad_dht.peer_routing import PeerRouting
        from libp2p.kad_dht.provider_store import ProviderStore
        from libp2p.kad_dht.routing_table import RoutingTable

        self._host = host
        self._port = port
        self._relays = relays
        self._own_addresses: list[multiaddr.Multiaddr] = []
        self._keys = keys
        self._on_peer = on_peer
        self._is_alone = is_alone
        self._seen_by_dht = cast(Any, _AdvertisingHost(host, []))
        self._routing = PeerRouting(
            self._seen_by_dht, RoutingTable(host.get_id(), self._seen_by_dht)
        )
        self._providers = ProviderStore(self._seen_by_dht, self._routing)
        self.dialed: set[ID] = set()  # DHT nodes we connected to in this round

    async def run(self) -> None:
        upnp = None
        try:
            upnp = await self._open_router_port()
            for pause in itertools.chain(RETRY_ALONE, itertools.repeat(RETRY_ALONE[-1])):
                try:
                    await self.meet()
                except Exception as e:
                    logger.warning("Internet discovery failed: %s", e)
                # Look again soon while alone, otherwise just stay findable
                for _ in range(RETRY_CONNECTED // pause):
                    await trio.sleep(pause)
                    if self._is_alone() or self._relays.changed:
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
        self._own_addresses = addrs
        if addrs:
            logger.info("Reachable from the internet at: %s", ", ".join(map(str, addrs)))
        else:
            logger.info("No public address, so others need a relay to reach this device")
        return upnp

    async def meet(self) -> list[PeerInfo]:
        """
        One round for every group: find the DHT nodes for its keys, ask them
        who else is there, and leave our own address where keys() says so.
        """
        self.dialed.clear()
        self._relays.changed = False
        try:
            start = await self._bootstrap()
            if not start:
                logger.warning("Internet discovery: no DHT node reachable")
                return []
            found: dict[ID, PeerInfo] = {}
            limit = trio.CapacityLimiter(DHT_PARALLEL_KEYS)

            async def meet_at(key: bytes, announce: bool) -> None:
                async with limit:
                    await self._meet_at(key, announce, start, found)

            async with trio.open_nursery() as nursery:
                for key, announce in self._keys():
                    nursery.start_soon(meet_at, key, announce)
            logger.info("Internet discovery: %d members found", len(found))
            return list(found.values())
        finally:
            with trio.CancelScope(deadline=trio.current_time() + 5, shield=True):
                await self._for_each(list(self.dialed), self._leave)

    async def _leave(self, node: ID) -> None:
        # Checked only now, since a member may just have been found behind this node
        if not self._relays.uses(node):
            await self._host.disconnect(node)

    async def _meet_at(
        self, key: bytes, announce: bool, start: list[ID], found: dict[ID, PeerInfo]
    ) -> None:
        nodes = await self._closest_nodes(key, start)
        here: dict[ID, PeerInfo] = {}
        await self._for_each(nodes, lambda n: self._ask_for_members(key, n, here))
        found.update(here)
        for info in here.values():
            self._on_peer(info)
        await self._relays.reserve(self.dialed)
        self._seen_by_dht.advertised = self._own_addresses + self._relays.addresses()
        if announce and self._seen_by_dht.advertised:

            async def announce_to(node: ID) -> None:
                # The return value is useless: public DHT nodes don't acknowledge
                await self._providers._send_add_provider(node, key)

            await self._for_each(nodes, announce_to, DHT_ANNOUNCE_TIMEOUT)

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
            self.dialed.add(peer_id)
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

    async def _closest_nodes(self, key: bytes, start: list[ID]) -> list[ID]:
        """Iterative Kademlia lookup of the nodes closest to a key."""
        candidates = set(start)
        answered: set[ID] = set()
        asked: set[ID] = {self._host.get_id()}

        async def ask(peer_id: ID) -> None:
            if peer_id not in start and not self._use_dialable_addrs(peer_id):
                return
            self.dialed.add(peer_id)
            closer = await self._routing._query_peer_for_closest(peer_id, key)
            if closer:
                answered.add(peer_id)
                candidates.update(closer)

        running: set[ID] = set()
        one_done = trio.Event()

        async def ask_in_background(peer_id: ID) -> None:
            nonlocal one_done
            with trio.move_on_after(DHT_QUERY_TIMEOUT):
                try:
                    await ask(peer_id)
                except Exception as e:
                    logger.debug("DHT request failed: %s", e)
            running.discard(peer_id)
            one_done.set()
            one_done = trio.Event()

        # A node that doesn't answer must not hold up the others
        with trio.move_on_after(DHT_LOOKUP_TIMEOUT):
            async with trio.open_nursery() as nursery:
                while True:
                    # Nodes that didn't answer make room for the next closest ones
                    alive = [
                        p for p in candidates if p in answered or p in running or p not in asked
                    ]
                    alive.sort(key=lambda p: dht_distance(key, p))
                    due = [p for p in alive[:DHT_CLOSEST] if p not in asked]
                    for peer_id in due[: DHT_PARALLEL - len(running)]:
                        asked.add(peer_id)
                        running.add(peer_id)
                        nursery.start_soon(ask_in_background, peer_id)
                    if not running:
                        break
                    await one_done.wait()
        return sorted(answered, key=lambda p: dht_distance(key, p))[:DHT_CLOSEST]

    async def _ask_for_members(self, key: bytes, node: ID, found: dict[ID, PeerInfo]) -> None:
        from libp2p.peer.peerinfo import PeerInfo

        infos, _ = await self._providers._get_providers_from_peer_with_closers(node, key)
        for info in infos:
            addrs = (
                dialable(info.addrs)[:MAX_MEMBER_ADDRESSES]
                + usable_circuits(info.addrs, dialable)[:MAX_MEMBER_ADDRESSES]
            )
            if addrs and info.peer_id != self._host.get_id():
                found[info.peer_id] = PeerInfo(info.peer_id, addrs)
