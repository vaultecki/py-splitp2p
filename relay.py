# Copyright 2025 ecki
# SPDX-License-Identifier: Apache-2.0

"""
Connections through public relays, for devices behind a router.

A relay is any node of the public IPFS network that offers Circuit Relay v2. We
keep a reservation at two of them, so others can reach us through them, and we
dial members through the relays they have named. DCUtR then tries to replace a
relayed connection by a direct one (hole punching).

A relay sees IP addresses, peer ids, times and amounts of data, but no contents:
the connection through it is encrypted between the two devices. Public relays
usually cut a connection after 128 KiB or 2 minutes, see sync.py for the
consequences.

py-libp2p accepts relayed connections and punches holes, but its own dialer
makes a reservation at every relay it only passes through, so reserving and
dialing are done here.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import multiaddr
import trio

if TYPE_CHECKING:
    from libp2p.abc import IHost
    from libp2p.peer.id import ID

logger = logging.getLogger(__name__)

HOP_PROTOCOL = "/libp2p/circuit/relay/0.2.0/hop"
KEEP_RELAYS = 2
MAX_ATTEMPTS = 8  # reservations to try per round of the discovery
ANSWER_TIMEOUT = 8  # seconds, like all times here
REFUSED_PAUSE = 30 * 60
RENEW_AFTER = 20 * 60  # public relays grant an hour
UPKEEP_INTERVAL = 5

AddressFilter = Callable[[Iterable[multiaddr.Multiaddr]], list[multiaddr.Multiaddr]]


# ---------------------------------------------------------------------------
# Addresses
# ---------------------------------------------------------------------------


def is_circuit(address: multiaddr.Multiaddr) -> bool:
    return "/p2p-circuit" in str(address)


def circuit_address(relay_address: multiaddr.Multiaddr, relay: ID) -> multiaddr.Multiaddr:
    return multiaddr.Multiaddr(f"{relay_address}/p2p/{relay}/p2p-circuit")


def relay_of(address: multiaddr.Multiaddr) -> tuple[multiaddr.Multiaddr, ID] | None:
    """The address and the id of the relay in <address>/p2p/<id>/p2p-circuit[/p2p/<id>]."""
    from libp2p.peer.id import ID

    way, separator, target = str(address).partition("/p2p-circuit")
    base, _, relay = way.rpartition("/p2p/")
    if not separator or not base or "/p2p-circuit" in target or "/p2p/" in base:
        return None
    try:
        return multiaddr.Multiaddr(base), ID.from_base58(relay)
    except Exception:
        return None


def usable_circuits(
    addresses: Iterable[multiaddr.Multiaddr], usable: AddressFilter
) -> list[multiaddr.Multiaddr]:
    """The circuit addresses whose relay has an address we can dial."""
    result = []
    for address in addresses:
        try:
            parts = relay_of(address)
        except Exception:
            continue  # contains something py-multiaddr doesn't know
        if parts and (bases := usable([parts[0]])):
            result.append(circuit_address(bases[0], parts[1]))
    return result


def is_relayed(connection: Any) -> bool:
    return any(is_circuit(address) for address in connection.get_transport_addresses())


# ---------------------------------------------------------------------------
# Relays
# ---------------------------------------------------------------------------


@dataclass
class _Reservation:
    addresses: list[multiaddr.Multiaddr]
    renew_at: float


@dataclass
class _Passage:
    """A relay we only pass through on the way to a member."""

    dialing: int = 0
    connections: list[Any] = field(default_factory=list)


class Relays:
    def __init__(self, host: IHost, usable: AddressFilter, is_member: Callable[[ID], bool]) -> None:
        self._host = host
        self._usable = usable
        self._is_member = is_member
        self._reservations: dict[ID, _Reservation] = {}
        self._passages: dict[ID, _Passage] = {}
        self._reserving = trio.Lock()
        self._refused: dict[ID, float] = {}  # until when not to ask again
        self.changed = False  # whether our addresses changed; reset by the discovery

    async def run(self) -> None:
        """Accepts relayed connections and looks after ours."""
        from libp2p.relay.circuit_v2.protocol import CircuitV2Protocol
        from libp2p.tools.anyio_service import background_trio_service

        async with (
            background_trio_service(CircuitV2Protocol(self._host)),
            background_trio_service(_hole_puncher(self._host, self._is_member)),
        ):
            while True:
                await trio.sleep(UPKEEP_INTERVAL)
                try:
                    await self._look_after()
                except Exception as e:
                    logger.warning("Problem with the relays: %s", repr(e))

    @property
    def reserved(self) -> list[ID]:
        return list(self._reservations)

    def uses(self, peer: ID) -> bool:
        """Whether the connection to this node must stay open."""
        return peer in self._reservations or peer in self._passages

    def addresses(self) -> list[multiaddr.Multiaddr]:
        """Where others can reach us through a relay."""
        return [
            circuit_address(address, relay)
            for relay, reservation in self._reservations.items()
            for address in reservation.addresses
        ]

    # ------------------------------------------------------------------
    # Being reachable
    # ------------------------------------------------------------------

    async def reserve(self, nodes: Iterable[ID]) -> None:
        """Asks connected nodes that offer it until there are enough relays."""
        async with self._reserving:
            await self._reserve(nodes)

    async def _reserve(self, nodes: Iterable[ID]) -> None:
        now = trio.current_time()
        self._refused = {peer: until for peer, until in self._refused.items() if until > now}
        candidates = [
            node
            for node in nodes
            if node not in self._reservations and node not in self._refused and self._offers(node)
        ][:MAX_ATTEMPTS]
        while candidates and (missing := KEEP_RELAYS - len(self._reservations)) > 0:
            async with trio.open_nursery() as nursery:
                for node in candidates[:missing]:
                    nursery.start_soon(self._reserve_at, node)
            del candidates[:missing]

    def _offers(self, node: ID) -> bool:
        try:
            return bool(self._host.get_peerstore().supports_protocols(node, [HOP_PROTOCOL]))
        except Exception:
            return False  # not identified yet

    async def _reserve_at(self, relay: ID) -> None:
        addresses = self._addresses_of(relay)
        expires = await self._ask_for_reservation(relay) if addresses else None
        if expires is None:
            self._refused[relay] = trio.current_time() + REFUSED_PAUSE
            return
        logger.info("Reachable through the relay %s", relay)
        valid_for = expires - time.time() if expires else 2 * RENEW_AFTER
        renew_in = min(RENEW_AFTER, max(valid_for / 2, UPKEEP_INTERVAL))
        self._reservations[relay] = _Reservation(addresses, trio.current_time() + renew_in)
        self.changed = True

    def _addresses_of(self, relay: ID) -> list[multiaddr.Multiaddr]:
        """One per IP version, preferably the one we have dialed ourselves."""
        dialed = [
            address
            for connection in self._host.get_network().get_connections(relay)
            if connection.muxed_conn.is_initiator
            for address in connection.get_transport_addresses()
        ]
        by_version: dict[str, multiaddr.Multiaddr] = {}
        for address in self._usable([*dialed, *self._host.get_peerstore().addrs(relay)]):
            by_version.setdefault(address.protocols()[0].name, address)
        return list(by_version.values())

    async def _ask_for_reservation(self, relay: ID) -> int | None:
        """The end of the reservation in unix time, 0 if unknown, None if refused."""
        from libp2p.relay.circuit_v2.pb.circuit_pb2 import HopMessage

        with trio.move_on_after(ANSWER_TIMEOUT):
            stream = None
            try:
                stream, answer = await self._ask(relay, HopMessage(type=HopMessage.RESERVE))
                return answer.reservation.expire
            except Exception as e:
                logger.debug("No reservation at %s: %s", relay, repr(e))
            finally:
                await _close(stream)
        return None

    async def _ask(self, relay: ID, message: Any) -> tuple[Any, Any]:
        """Sends a message to a relay. Raises ConnectionError if it refuses."""
        from libp2p.custom_types import TProtocol
        from libp2p.relay.circuit_v2.pb.circuit_pb2 import HopMessage, Status
        from libp2p.relay.circuit_v2.utils import read_delimited_msg, write_delimited_msg

        stream = await self._host.new_stream(relay, [TProtocol(HOP_PROTOCOL)])
        try:
            await write_delimited_msg(stream, message)
            answer = await read_delimited_msg(stream, HopMessage)
            if answer.type != HopMessage.STATUS or answer.status != Status.OK:
                raise ConnectionError(f"the relay refused with status {answer.status}")
        except BaseException:
            await _close(stream)
            raise
        return stream, answer

    async def _look_after(self) -> None:
        connected = self._host.get_network().get_connections_map()  # type: ignore[attr-defined]
        for relay, reservation in list(self._reservations.items()):
            if not connected.get(relay):
                logger.info("Lost the relay %s", relay)
                del self._reservations[relay]
                self.changed = True
            elif reservation.renew_at <= trio.current_time():
                if (await self._ask_for_reservation(relay)) is None:
                    self._refused[relay] = trio.current_time() + REFUSED_PAUSE
                    await self._leave(relay)
                    del self._reservations[relay]
                    self.changed = True
                else:
                    reservation.renew_at = trio.current_time() + RENEW_AFTER
        for relay, passage in list(self._passages.items()):
            open_now = [c for peer in connected.values() for c in peer]
            passage.connections = [
                c for c in passage.connections if any(c is other for other in open_now)
            ]
            if not passage.dialing and not passage.connections:
                if relay not in self._reservations:
                    await self._leave(relay)
                if not passage.dialing:  # nobody needed it in the meantime
                    self._passages.pop(relay, None)

    async def _leave(self, relay: ID) -> None:
        with trio.move_on_after(ANSWER_TIMEOUT):
            await self._host.disconnect(relay)

    # ------------------------------------------------------------------
    # Reaching others
    # ------------------------------------------------------------------

    async def dial(self, peer: ID, address: multiaddr.Multiaddr) -> None:
        """Connects to a device through the relay in a circuit address."""
        from libp2p.connection_types import ConnectionType
        from libp2p.network.connection.raw_connection import RawConnection
        from libp2p.peer.peerinfo import PeerInfo
        from libp2p.relay.circuit_v2.pb.circuit_pb2 import HopMessage, PeerId

        parts = relay_of(address)
        if parts is None or parts[1] in (peer, self._host.get_id()):
            raise ValueError(f"not a usable circuit address: {address}")
        relay_address, relay = parts
        passage = self._passages.setdefault(relay, _Passage())
        passage.dialing += 1
        stream = None
        try:
            await self._host.connect(PeerInfo(relay, [relay_address]))
            connect = HopMessage(type=HopMessage.CONNECT, peer=PeerId(id=peer.to_bytes()))
            stream, _ = await self._ask(relay, connect)
            whole = multiaddr.Multiaddr(f"{circuit_address(relay_address, relay)}/p2p/{peer}")
            raw = RawConnection(stream, True, ConnectionType.RELAYED, [whole])
            connection: Any = await self._host.upgrade_outbound_connection(raw, peer)  # type: ignore[attr-defined]
            connection.set_transport_info([whole], ConnectionType.RELAYED)
            passage.connections.append(connection)
        except BaseException:
            await _close(stream)
            raise
        finally:
            passage.dialing -= 1


async def _close(stream: Any) -> None:
    if stream is not None:
        with trio.CancelScope(deadline=trio.current_time() + 2, shield=True):
            try:
                await stream.close()
            except Exception as e:
                logger.debug("Cannot close a stream: %s", repr(e))


def _listen_source(host: IHost, version: str) -> tuple[str, int] | None:
    """Our TCP listener for "ip4" or "ip6". Routers usually keep the port of a
    connection, so others can only guess it if the connection starts from there."""
    for address in host.get_transport_addrs():
        if [p.name for p in address.protocols()][:2] == [version, "tcp"]:
            return str(address.value_for_protocol(version)), int(
                str(address.value_for_protocol("tcp"))
            )
    return None


def _hole_puncher(host: IHost, is_member: Callable[[ID], bool]) -> Any:
    """DCUtR, but only with members: it tells the other side our addresses and
    dials whatever addresses the other side names."""
    from libp2p.relay.circuit_v2.dcutr import DCUtRProtocol

    class HolePuncher(DCUtRProtocol):
        async def _handle_dcutr_stream(self, stream: Any) -> None:
            if is_member(stream.muxed_conn.peer_id):
                await super()._handle_dcutr_stream(stream)
            else:
                await stream.reset()

        async def initiate_hole_punch(self, peer_id: ID) -> bool:
            return is_member(peer_id) and await super().initiate_hole_punch(peer_id)

        async def _dial_peer(
            self,
            peer_id: ID,
            addr: multiaddr.Multiaddr,
            source: tuple[str, int] | None = None,
            as_responder: bool = False,
        ) -> None:
            version = addr.protocols()[0].name
            host = addr.value_for_protocol(version)
            if host in ("0.0.0.0", "::"):  # the other side's listen address, no destination
                return
            if source is not None:
                # libp2p takes the first listen address, even if it is IPv6 and
                # the destination is IPv4
                source = _listen_source(self.host, version)
            await super()._dial_peer(peer_id, addr, source, as_responder)

    return HolePuncher(host)
