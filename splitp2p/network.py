# Copyright 2025 ecki
# SPDX-License-Identifier: Apache-2.0

"""
Connects the sync protocol to libp2p.

One node serves all groups. It runs in its own thread, since py-libp2p needs
trio. Everything the protocol decides is in sync.py; this module only finds and
keeps connections and moves sealed bytes.

  GUI → node: methods of Network, callable from any thread
  node → GUI: on_event(), called on the thread of the node

A message is its length (u32, big-endian) followed by the sealed bytes. Each
request has its own stream, closed after the response.
"""

from __future__ import annotations

import contextlib
import errno
import ipaddress
import logging
import os
import re
import secrets
import socket
import threading
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from typing import TYPE_CHECKING, Any

import trio

from splitp2p import sync
from splitp2p.relay import Relays, is_circuit, is_relayed
from splitp2p.sync import GroupStatus, Sync

if TYPE_CHECKING:
    from libp2p.abc import IHost
    from libp2p.peer.id import ID
    from libp2p.peer.peerinfo import PeerInfo
    from nacl.signing import SigningKey

    from splitp2p.attachments import FileStore
    from splitp2p.discovery import InternetDiscovery
    from splitp2p.records import Record
    from splitp2p.storage import Store

logger = logging.getLogger(__name__)

PROTOCOL = "/splitp2p/sync/2"
WRITE_SIZE = 16_384  # libp2p refuses single writes above 65,535 bytes

# Limits before and after a peer has shown that it is in a common group
MAX_STRANGER_MESSAGE = 64 * 1024
MAX_STRANGER_REQUESTS = 4
MAX_MESSAGE = 4 * 1024 * 1024
MAX_REQUESTS = 24
MAX_UNPROCESSED = 64 * 1024 * 1024  # all received messages together

TICK = 1  # seconds, like all times here
REQUEST_TIMEOUT = 30
CONNECT_TIMEOUT = 6  # per address
RELAY_CONNECT_TIMEOUT = 15
RELAY_PAUSE = 120  # between two relayed connections to the same device
PING_INTERVAL = 15
STOP_TIMEOUT = 1.5  # for closing the connections
PING_TIMEOUT = 10
MAX_PING_FAILURES = 2
RETRY = (2, 5, 15, 60)
RETRY_LATER = 300
STRANGER_PAUSE = 600
LAN_ADDRESS_AGE = 360
INTERNET_ADDRESS_AGE = 3600


@dataclass(frozen=True)
class Online:
    """The node has started, or stopped if there is no peer id."""

    peer_id: str = ""


@dataclass(frozen=True)
class ConnectResult:
    """Result of connect_to_peer(); `error` is empty on success."""

    address: str
    error: str


NetworkEvent = sync.Event | Online | ConnectResult

_WAY = {True: "through a relay", False: "directly"}


# ---------------------------------------------------------------------------
# Addresses and ports
# ---------------------------------------------------------------------------


def random_port() -> int:
    """For the first start; kept afterwards, so that addresses stay valid."""
    return 10_000 + secrets.randbelow(22_000)


def _port_is_free(port: int) -> bool:
    for family, host in ((socket.AF_INET, "0.0.0.0"), (socket.AF_INET6, "::")):
        try:
            sock = socket.socket(family, socket.SOCK_STREAM)
        except OSError:
            continue  # no IPv6 on this system
        with sock:
            if family == socket.AF_INET6:
                sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            if os.name == "posix":  # elsewhere it would allow sharing a used port
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind((host, port))
            except OSError as e:
                if e.errno == errno.EADDRNOTAVAIL:
                    continue  # IPv6 switched off
                return False
    return True


def pick_port(preferred: int) -> int:
    """The preferred port, or another one for this session if it is taken."""
    if preferred and _port_is_free(preferred):
        return preferred
    with socket.socket() as sock:
        sock.bind(("0.0.0.0", 0))
        return sock.getsockname()[1]


def _build_listen_addrs(port: int, local_only: bool) -> list:
    import multiaddr as _ma

    if local_only:
        return [_ma.Multiaddr(f"/ip4/127.0.0.1/tcp/{port}")]
    addrs = [_ma.Multiaddr(f"/ip4/0.0.0.0/tcp/{port}")]
    if socket.has_ipv6:
        addrs.append(_ma.Multiaddr(f"/ip6/::/tcp/{port}"))
    return addrs


def parse_peer_address(text: str) -> str:
    """
    Turns what the user typed into a multiaddr string. Accepts "1.2.3.4:8000",
    "[2001:db8::1]:8000" and multiaddrs with or without a peer id.
    Raises ValueError for anything else.
    """
    import multiaddr as _ma

    text = text.strip()
    if not text.startswith("/"):
        host, sep, port = text.rpartition(":")
        bracketed = host.startswith("[") and host.endswith("]")
        try:
            ip = ipaddress.ip_address(host[1:-1] if bracketed else host)
            valid = bool(sep) and bracketed == (ip.version == 6) and 0 < int(port) < 65536
        except ValueError:
            valid = False
        if not valid or getattr(ip, "scope_id", None):
            raise ValueError(f"not an IP:port address: {text!r}")
        text = f"/ip{ip.version}/{ip}/tcp/{int(port)}"
    try:
        addr = _ma.Multiaddr(text)
        names = [p.name for p in addr.protocols()]
    except Exception as e:
        raise ValueError(f"not a valid multiaddr: {text!r}") from e
    if names[:2] not in (["ip4", "tcp"], ["ip6", "tcp"]) or names[2:] not in ([], ["p2p"]):
        raise ValueError("only /ip4|ip6/.../tcp/...[/p2p/...] addresses are supported")
    return str(addr)


_ACTUAL_PEER_ID_RE = re.compile(r"remote_peer_id_from_pubkey=(\w+)")


def _peer_id_from_handshake_error(error: BaseException) -> str | None:
    """Finds the real peer id in a failed dial (see Network._ask_peer_id)."""
    todo: list = [error]
    seen: set[int] = set()
    while todo:
        exc = todo.pop()
        if exc is None or id(exc) in seen:
            continue
        seen.add(id(exc))
        if match := _ACTUAL_PEER_ID_RE.search(str(exc)):
            return match.group(1)
        todo += [exc.__cause__, exc.__context__, *getattr(exc, "exceptions", ())]
    return None


# ---------------------------------------------------------------------------
# Messages on a stream
# ---------------------------------------------------------------------------


class _Budget:
    """Room for received messages that are not processed yet."""

    def __init__(self, size: int) -> None:
        self._free = size
        self._changed = trio.Condition()

    @contextlib.asynccontextmanager
    async def reserve(self, size: int):
        async with self._changed:
            while self._free < size:
                await self._changed.wait()
            self._free -= size
        try:
            yield
        finally:
            self._free += size
            with trio.CancelScope(shield=True):
                async with self._changed:
                    self._changed.notify_all()


async def _read_exactly(stream, size: int) -> bytes:
    data = bytearray()
    while len(data) < size:
        chunk = await stream.read(min(size - len(data), 65_536))
        if not chunk:
            raise EOFError("the stream ended early")
        data += chunk
    return bytes(data)


async def _read_length(stream, limit: int) -> int:
    size = int.from_bytes(await _read_exactly(stream, 4))
    if size > limit:
        raise ValueError("message too large")
    return size


async def _write_message(stream, data: bytes) -> None:
    data = len(data).to_bytes(4) + data
    for i in range(0, len(data), WRITE_SIZE):
        await stream.write(data[i : i + WRITE_SIZE])


# ---------------------------------------------------------------------------
# Node
# ---------------------------------------------------------------------------


@dataclass
class _Target:
    """A device to connect to, found by a discovery or entered by the user."""

    addresses: dict[Any, float] = field(default_factory=dict)  # address → valid until
    failures: int = 0
    next: float = 0
    next_relayed: float = 0


def _dial_only_on_request(host: IHost) -> None:
    """
    By default libp2p connects to up to 200 of the nodes it has ever heard of.
    This cannot be configured without also closing connections we want to keep.
    """

    async def never() -> None: ...

    host.get_network().auto_connector.start = never  # type: ignore[attr-defined]


class Network:
    def __init__(
        self,
        store: Store,
        key: SigningKey,
        network_key: SigningKey,
        on_event: Callable[[NetworkEvent], None],
        *,
        files: FileStore | None = None,
        port: int = 0,
        internet_discovery: bool = False,
        lan_discovery: bool = True,
        local_only: bool = False,
    ) -> None:
        self._store = store
        self._key = key
        self._network_key = network_key
        self._on_event = on_event
        self._files = files
        self._preferred_port = port
        self._use_internet = internet_discovery
        self._use_lan = lan_discovery
        self._local_only = local_only

        self.peer_id = ""
        self.port = 0  # 0 before the node has started
        self._status: dict[bytes, GroupStatus] = {}

        # Only for the thread of the node
        self._host: IHost
        self._sync: Sync
        self._budget: _Budget
        self._nursery: trio.Nursery
        self._internet: InternetDiscovery | None = None
        self._relays: Relays | None = None
        self._connections: dict[ID, list] = {}
        self._requests: Counter[bytes] = Counter()
        self._targets: dict[ID, _Target] = {}
        self._dialing: set[ID] = set()

        self._token: trio.lowlevel.TrioToken | None = None
        self._stopped = False
        self._thread = threading.Thread(target=self._run, daemon=True, name="P2PNetwork")

    # ------------------------------------------------------------------
    # For the GUI, from any thread
    # ------------------------------------------------------------------

    def start(self) -> None:
        self._thread.start()

    def stop(self, timeout: float = 3) -> None:
        self._stopped = True
        self._post(lambda: self._nursery.cancel_scope.cancel())
        if self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join(timeout)

    @property
    def is_online(self) -> bool:
        return bool(self.peer_id)

    def status(self, group: bytes) -> GroupStatus:
        return self._status.get(group, GroupStatus())

    def created(self, record: Record) -> None:
        """Must follow every own change of a record."""
        self._post(lambda: self._sync.created(time.monotonic(), record))

    def groups_changed(self) -> None:
        """Must follow every joined or deleted group."""

        def recheck() -> None:
            self._sync.recheck(time.monotonic())
            # Devices turned away earlier may now share a group
            for target in self._targets.values():
                target.next = 0

        self._post(recheck)

    def sync_now(self) -> None:
        def greet() -> None:
            for target in self._targets.values():
                target.next = 0
            self._sync.greet_all(time.monotonic())

        self._post(greet)

    def connect_to_peer(self, address: str) -> None:
        """Reports a ConnectResult and keeps trying after a lost connection."""
        self._post(lambda: self._nursery.start_soon(self._connect_addr, address))

    def _post(self, action: Callable[[], object]) -> None:
        """Runs something on the thread of the node, if it runs at all."""

        def run() -> None:
            try:
                action()
                self._after_sync()
            except Exception:
                logger.exception("Internal network error")

        if self._token and self.is_online:
            with contextlib.suppress(trio.RunFinishedError):
                self._token.run_sync_soon(run)

    # ------------------------------------------------------------------
    # Running
    # ------------------------------------------------------------------

    def _run(self) -> None:
        try:
            trio.run(self._main)
        except Exception as e:
            logger.error("The network has stopped: %s", repr(e))
        finally:
            self.peer_id = ""
            self._status = {}
            self._on_event(Online())

    async def _main(self) -> None:
        from libp2p import new_host
        from libp2p.crypto.ed25519 import create_new_key_pair
        from libp2p.custom_types import TProtocol

        if not os.environ.get("LIBP2P_DEBUG"):
            # It warns about every failed attempt, which is normal life here
            logging.getLogger("libp2p").setLevel(logging.CRITICAL)
        self._token = trio.lowlevel.current_trio_token()
        self._budget = _Budget(MAX_UNPROCESSED)
        self.port = pick_port(self._preferred_port)
        listen_addrs = _build_listen_addrs(self.port, self._local_only)
        # A lasting key, so others recognize the device after a restart
        key_pair = create_new_key_pair(bytes(self._network_key))
        self._host = new_host(key_pair=key_pair, listen_addrs=listen_addrs)
        _dial_only_on_request(self._host)
        peer_id = self._host.get_id()
        self._sync = Sync(peer_id.to_bytes(), self._key, self._store, self._files)
        self._host.set_stream_handler(TProtocol(PROTOCOL), self._serve)

        # The host only lives inside this block
        async with self._host.run(listen_addrs):
            if not self._host.get_addrs():
                raise OSError(f"cannot listen on port {self.port}")
            async with trio.open_nursery() as nursery:
                self._nursery = nursery
                self.peer_id = str(peer_id)
                logger.info("Listening on port %d as %s", self.port, peer_id)
                self._on_event(Online(str(peer_id)))
                if self._stopped:
                    return
                nursery.start_soon(self._ping_loop)
                if self._use_lan:
                    nursery.start_soon(self._lan_discovery)
                if self._use_internet:
                    nursery.start_soon(self._internet_discovery)
                while True:
                    try:
                        self._watch_connections()
                        self._sync.tick(time.monotonic())
                        self._after_sync()
                        self._dial_due()
                    except Exception:
                        logger.exception("Internal network error")
                    await trio.sleep(TICK)
            # libp2p leaves connections open that it has made itself. Without
            # this, the others notice only much later that we are gone.
            with trio.move_on_after(STOP_TIMEOUT):
                async with trio.open_nursery() as closing:
                    for peer in list(self._host.get_network().get_connections_map()):  # type: ignore[attr-defined]
                        closing.start_soon(self._disconnect, peer)

    def _watch_connections(self) -> None:
        """Tells the protocol about new and lost connections."""
        now = time.monotonic()
        current = {
            peer: list(conns)
            for peer, conns in self._host.get_network().get_connections_map().items()  # type: ignore[attr-defined]
            if conns and not self._is_dht_node(peer)
        }
        for peer, old in list(self._connections.items()):
            # If none of the old ones is left, the peer has forgotten us, too
            if not any(a is b for a in old for b in current.get(peer, [])):
                del self._connections[peer]
                self._sync.disconnected(now, peer.to_bytes())
        for peer, connections in current.items():
            relayed = [c for c in connections if is_relayed(c)]
            only_relayed = len(relayed) == len(connections)
            if peer not in self._connections:
                logger.info("Connected to %s %s", peer, _WAY[only_relayed])
                self._sync.connected(now, peer.to_bytes(), only_relayed)
                if target := self._targets.get(peer):
                    target.failures = 0
            elif only_relayed != self._sync.is_relayed(peer.to_bytes()):
                logger.info("%s is now connected %s", peer, _WAY[only_relayed])
                self._sync.set_relayed(peer.to_bytes(), only_relayed)
            if not only_relayed:
                for connection in relayed:
                    if not connection.get_streams():  # let running requests finish
                        self._nursery.start_soon(self._close, connection)
            self._connections[peer] = connections

    def _is_dht_node(self, peer: ID) -> bool:
        """Nodes we only ask for other members or use as a relay."""
        used = (self._internet is not None and peer in self._internet.dialed) or (
            self._relays is not None and self._relays.uses(peer)
        )
        return used and not self._sync.is_connected(peer.to_bytes())

    def _after_sync(self) -> None:
        """Does what the protocol asks for."""
        from libp2p.peer.id import ID

        events: list[sync.Event] = []
        for action in self._sync.take_actions():
            match action:
                case sync.SendRequest():
                    self._nursery.start_soon(self._request, action)
                case sync.Disconnect():
                    peer = ID(action.peer)
                    if target := self._targets.get(peer):
                        target.next = time.monotonic() + STRANGER_PAUSE
                    self._nursery.start_soon(self._disconnect, peer)
                case _:
                    events.append(action)
        if events:
            groups = [info.id for info in self._store.groups()]
            self._status = {group: self._sync.status(group) for group in groups}
        for event in events:
            self._on_event(event)

    async def _disconnect(self, peer: ID) -> None:
        with trio.move_on_after(PING_TIMEOUT):
            try:
                await self._host.disconnect(peer)
            except Exception as e:
                logger.debug("Cannot disconnect: %s", e)

    @staticmethod
    async def _close(connection: Any) -> None:
        with trio.move_on_after(PING_TIMEOUT):
            try:
                await connection.close()
            except Exception as e:
                logger.debug("Cannot close a connection: %s", e)

    async def _ping_loop(self) -> None:
        """Notices devices that vanished without saying goodbye."""
        from libp2p.host.ping import PingService

        failures: Counter[ID] = Counter()

        async def ping(peer: ID) -> None:
            # A service keeps its stream for the next ping, which fails if the
            # other side has closed the idle stream by then
            service = PingService(self._host)
            with trio.move_on_after(PING_TIMEOUT):
                try:
                    await service.ping(peer)
                    failures.pop(peer, None)
                    return
                except Exception as e:
                    logger.debug("Ping to %s failed: %s", peer, repr(e))
                finally:
                    await service.aclose()
            failures[peer] += 1
            if failures[peer] >= MAX_PING_FAILURES:
                del failures[peer]
                logger.info("%s does not answer any more", peer)
                await self._disconnect(peer)

        while True:
            await trio.sleep(PING_INTERVAL)
            async with trio.open_nursery() as nursery:
                relays = self._relays.reserved if self._relays else []
                for peer in {*self._connections, *relays}:
                    nursery.start_soon(ping, peer)

    # ------------------------------------------------------------------
    # Messages
    # ------------------------------------------------------------------

    def _message_limit(self, peer: bytes) -> int:
        return MAX_MESSAGE if self._sync.is_greeted(peer) else MAX_STRANGER_MESSAGE

    async def _serve(self, stream) -> None:
        """Answers one request."""
        peer = stream.muxed_conn.peer_id.to_bytes()
        limit = MAX_REQUESTS if self._sync.is_greeted(peer) else MAX_STRANGER_REQUESTS
        answered = False
        if self._requests[peer] < limit:
            self._requests[peer] += 1
            try:
                with trio.fail_after(REQUEST_TIMEOUT):
                    size = await _read_length(stream, self._message_limit(peer))
                    async with self._budget.reserve(size):
                        data = await _read_exactly(stream, size)
                        if not self._sync.is_connected(peer) or self._sync.is_relayed(peer):
                            self._watch_connections()
                        answer = self._sync.request(time.monotonic(), peer, data)
                    self._after_sync()
                    if answer is not None:
                        await _write_message(stream, answer)
                        answered = True
            except Exception as e:
                logger.debug("Request not answered: %s", repr(e))
            finally:
                self._requests[peer] -= 1
                if not self._requests[peer]:
                    del self._requests[peer]
        with contextlib.suppress(Exception):
            await (stream.close() if answered else stream.reset())

    async def _request(self, action: sync.SendRequest) -> None:
        """Sends one request and passes on the response."""
        from libp2p.custom_types import TProtocol
        from libp2p.peer.id import ID

        response = None
        stream = None
        try:
            with trio.fail_after(REQUEST_TIMEOUT):
                peer = ID(action.peer)
                if peer in self._connections:  # new_stream() would dial on its own
                    stream = await self._host.new_stream(peer, [TProtocol(PROTOCOL)])
                    await _write_message(stream, action.data)
                    await stream.close_write()  # type: ignore[attr-defined]
                    size = await _read_length(stream, self._message_limit(action.peer))
                    async with self._budget.reserve(size):
                        response = await _read_exactly(stream, size)
        except Exception as e:
            logger.debug("Request failed: %s", repr(e))
        try:
            self._sync.response(time.monotonic(), action.tag, response)
            self._after_sync()
        except Exception:
            logger.exception("Internal network error")
        if stream:
            with trio.move_on_after(PING_TIMEOUT), contextlib.suppress(Exception):
                await (stream.close() if response else stream.reset())

    # ------------------------------------------------------------------
    # Finding and connecting devices
    # ------------------------------------------------------------------

    def _add_target(self, info: PeerInfo, valid_for: float) -> None:
        if info.peer_id == self._host.get_id():
            return
        target = self._targets.setdefault(info.peer_id, _Target())
        until = time.monotonic() + valid_for
        for address in info.addrs:
            target.addresses[address] = max(until, target.addresses.get(address, 0))

    def _dial_due(self) -> None:
        now = time.monotonic()
        for peer, target in list(self._targets.items()):
            target.addresses = {a: t for a, t in target.addresses.items() if t > now}
            if not target.addresses:
                del self._targets[peer]
            elif target.next <= now and (
                peer not in self._connections or self._sync.is_relayed(peer.to_bytes())
            ):
                # The latest addresses first, but relays only if nothing else works
                addresses = sorted(target.addresses, key=lambda a: -target.addresses[a])
                direct = [a for a in addresses if not is_circuit(a)]
                circuits = [a for a in addresses if is_circuit(a)]
                if peer in self._connections or target.next_relayed > now:
                    circuits = []
                if direct or circuits:
                    late = target.failures >= len(RETRY)
                    target.next = now + (RETRY_LATER if late else RETRY[target.failures])
                    target.failures += 1
                    self._nursery.start_soon(self._dial, peer, direct + circuits)

    async def _dial(self, peer: ID, addresses: list) -> bool:
        """Connects to a device, trying its addresses one by one."""
        from libp2p.peer.peerinfo import PeerInfo

        if peer in self._dialing:
            return False
        self._dialing.add(peer)
        try:
            swarm: Any = self._host.get_network()
            for address in addresses:
                connections = swarm.get_connections(peer)
                if any(not is_relayed(c) for c in connections) or (
                    connections and is_circuit(address)
                ):
                    break
                circuit = is_circuit(address)
                with trio.move_on_after(RELAY_CONNECT_TIMEOUT if circuit else CONNECT_TIMEOUT):
                    try:
                        if circuit:
                            if self._relays:
                                await self._relays.dial(peer, address)
                        elif connections:  # connect() would be content with the relay
                            await swarm.dial_addr(address, peer)
                        else:
                            self._host.get_peerstore().clear_addrs(peer)
                            await self._host.connect(PeerInfo(peer, [address]))
                    except Exception as e:
                        logger.debug("Cannot connect to %s at %s: %s", peer, address, e)
                if circuit and (target := self._targets.get(peer)):
                    target.next_relayed = time.monotonic() + RELAY_PAUSE
            return peer in self._host.get_connected_peers()
        finally:
            self._dialing.discard(peer)

    async def _ask_peer_id(self, addr) -> str:
        """
        Finds out who listens at an address given without a peer id.

        libp2p only dials peers whose id it knows. So we dial a made-up one:
        the handshake fails, and the error names the id the other side proved.
        A single attempt, since host.connect() would retry the "failure".
        """
        from libp2p.crypto.ed25519 import create_new_key_pair
        from libp2p.peer.id import ID

        made_up = ID.from_pubkey(create_new_key_pair().public_key)
        swarm: Any = self._host.get_network()
        try:
            with trio.fail_after(CONNECT_TIMEOUT):
                await swarm._dial_addr_single_attempt(addr, made_up)
        except Exception as e:
            if peer_id := _peer_id_from_handshake_error(e):
                return peer_id
            raise ConnectionError("nobody answered at this address") from e
        raise ConnectionError("the other side did not identify itself")

    async def _connect_addr(self, address: str) -> None:
        import multiaddr as _ma
        from libp2p.peer.id import ID
        from libp2p.peer.peerinfo import PeerInfo

        error = ""
        try:
            base, _, peer_id = parse_peer_address(address).partition("/p2p/")
            addr = _ma.Multiaddr(base)
            peer = ID.from_base58(peer_id or await self._ask_peer_id(addr))
            if peer == self._host.get_id():
                error = "this is your own address"
            else:
                self._add_target(PeerInfo(peer, [addr]), float("inf"))
                if not await self._dial(peer, [addr]):
                    error = "no connection possible"
        except Exception as e:
            error = str(e) or repr(e)
        if error:
            logger.warning("Manual connect to %s failed: %s", address, error)
        self._on_event(ConnectResult(address, error))

    async def _lan_discovery(self) -> None:
        from splitp2p.discovery import LanDiscovery

        lan = LanDiscovery(
            self.peer_id, self.port, lambda info: self._add_target(info, LAN_ADDRESS_AGE)
        )
        try:
            await lan.run()
        except Exception as e:
            logger.warning("No search in the local network: %s", repr(e))

    @staticmethod
    async def _run_relays(relays: Relays) -> None:
        try:
            await relays.run()
        except Exception as e:
            logger.error("Connections through relays are not possible: %s", repr(e))

    def _dht_keys(self) -> list[tuple[bytes, bool]]:
        """Of today, where we leave our address, and of yesterday."""
        today = int(time.time()) // 86_400
        groups = [info.keys for info in self._store.groups()]
        return [
            (keys.dht_multihash(day), day == today) for keys in groups for day in (today, today - 1)
        ]

    async def _internet_discovery(self) -> None:

        from splitp2p.discovery import InternetDiscovery, dialable

        def is_member(peer: ID) -> bool:
            return self._sync.is_greeted(peer.to_bytes())

        usable = partial(dialable, public_only=not self._local_only)
        self._relays = Relays(self._host, usable, is_member)
        self._nursery.start_soon(self._run_relays, self._relays)
        try:
            self._internet = InternetDiscovery(
                self._host,
                self.port,
                self._relays,
                self._dht_keys,
                lambda info: self._add_target(info, INTERNET_ADDRESS_AGE),
                lambda: not any(status.peers for status in self._status.values()),
            )
            await self._internet.run()
        except Exception as e:
            logger.error("Internet discovery stopped: %s", repr(e))
