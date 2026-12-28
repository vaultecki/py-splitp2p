# Copyright [2025] [ecki]
# SPDX-License-Identifier: Apache-2.0

"""
Network Layer — P2P Expense Sync

py-libp2p uses trio as async backend.
Runs in a daemon thread via trio.run().

Thread communication:
  tkinter → Trio : queue.SimpleQueue (commands + outgoing packets)
  Trio → tkinter : callbacks.on_*()  (scheduled via root.after(0, ...))

Three protocols:
  /splitp2p/sync/1.0     — GossipSub broadcast (real-time updates)
  /splitp2p/files/1.0    — direct stream: SHA-256 request → encrypted chunks
  /splitp2p/history/1.0  — direct stream: delta sync via Lamport maps

Wire format for synced records:
  Encrypted: {"type": "expense"|"settlement"|"comment"|"attachment"|"split",
               "id": str, "timestamp": int, "data": hex(encrypt_record(...))}
  Plaintext: {"type": "user", "pubkey": str, "data": {...}, "signature": str}
  Users are not encrypted — display names visible to anyone with the topic UUID.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import ipaddress
import json
import logging
import os
import queue as _queue
import re
import socket
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from libp2p.abc import IHost, ISubscriptionAPI
    from libp2p.peer.peerinfo import PeerInfo
    from libp2p.pubsub.gossipsub import GossipSub
    from libp2p.pubsub.pubsub import Pubsub

    from models import User

logger = logging.getLogger(__name__)

SYNC_PROTOCOL = "/splitp2p/sync/1.0"
FILE_PROTOCOL = "/splitp2p/files/1.0"
HISTORY_PROTOCOL = "/splitp2p/history/1.0"  # delta sync via Lamport maps
CHUNK_SIZE = 16_384
MAX_REQUEST_SIZE = 16 * 1024 * 1024  # history request (Lamport map of the whole group)
P2P_PORT = 8000
DOWNLOAD_RETRIES = 3
RETRY_BACKOFF = (1, 3, 7)

PORT_ATTEMPTS = 20  # neighbouring ports to try before letting the OS choose
CONNECT_TIMEOUT = 6  # per address
RECONNECT_ATTEMPTS = 40
RECONNECT_INTERVAL = 15

_SHA256_RE = re.compile(r"[0-9a-f]{64}")


def is_valid_sha256(value: object) -> bool:
    """Hashes from peers become file names, so anything else must be refused."""
    return isinstance(value, str) and _SHA256_RE.fullmatch(value) is not None


async def _write_all(stream, data: bytes) -> None:
    """Writes in pieces: libp2p refuses single writes above 65535 bytes."""
    for i in range(0, len(data), CHUNK_SIZE):
        await stream.write(data[i : i + CHUNK_SIZE])


async def _read_line(stream) -> bytes:
    """Reads up to the first newline; one read() may return only a part."""
    buf = bytearray()
    while True:
        chunk = await stream.read(CHUNK_SIZE)
        if not chunk:
            return bytes(buf)
        end = chunk.find(b"\n")
        if end >= 0:
            return bytes(buf + chunk[:end])
        buf += chunk
        if len(buf) > MAX_REQUEST_SIZE:
            raise ValueError("history request too large")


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


def pick_port(preferred: int = P2P_PORT) -> int:
    """The preferred port or the next free one, so several instances can run."""
    for port in range(preferred, preferred + PORT_ATTEMPTS):
        if _port_is_free(port):
            return port
    with socket.socket() as sock:
        sock.bind(("0.0.0.0", 0))
        return sock.getsockname()[1]


def _build_listen_addrs(port: int) -> list:
    import multiaddr as _ma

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
    """Finds the real peer id in a failed dial (see P2PNetwork._ask_peer_id)."""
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
# Callbacks — all receive model objects, not blobs
# ---------------------------------------------------------------------------


class NetworkCallbacks:
    def on_expense_received(self, expense) -> None:
        pass

    def on_settlement_received(self, settlement) -> None:
        pass

    def on_comment_received(self, comment) -> None:
        pass

    def on_attachment_received(self, attachment) -> None:
        pass

    def on_split_received(self, split) -> None:
        pass

    def on_user_received(self, user) -> None:
        pass

    def on_peer_connected(self, peer_id: str) -> None:
        pass

    def on_peer_disconnected(self, peer_id: str) -> None:
        pass

    def on_status_changed(self, online: bool, peer_id: str) -> None:
        pass

    def on_file_received(self, sha256: str) -> None:
        pass

    def on_history_synced(self, counts: dict) -> None:
        pass

    def on_history_failed(self, peer_id: str) -> None:
        pass

    def on_connect_result(self, address: str, error: str) -> None:
        """Result of connect_to_peer(); error is empty on success."""


# ---------------------------------------------------------------------------
# P2PNetwork
# ---------------------------------------------------------------------------


class P2PNetwork:
    def __init__(
        self,
        group_key: bytes,
        topic_id: str,
        callbacks: NetworkCallbacks,
        db=None,
        group_id: str = "",
        internet_discovery: bool = False,
    ):
        self.callbacks = callbacks
        self._group_key = group_key  # 32-byte SecretBox key
        self.topic_id = f"splitp2p-{topic_id}"
        self._db = db  # sqlite3 connection for history sync
        self._group_id = group_id  # for storage queries
        self._own_user: User | None = None
        self._internet_discovery = internet_discovery
        self._port = 0
        self._host: IHost | None = None
        self._pubsub: Pubsub | None = None
        self._router: GossipSub | None = None
        self._sub: ISubscriptionAPI | None = None
        self._running = False
        self._peers: set[str] = set()  # connected members of this group
        self._known_addrs: dict[str, list] = {}  # group peers' addresses, for reconnecting
        self._dialing: set[str] = set()
        self._cmd_queue: _queue.SimpleQueue[dict] = _queue.SimpleQueue()
        logger.info("Topic ID set: %s", self.topic_id)

    def set_own_user(self, user: User) -> None:
        """The own (signed) member record, announced to every peer that connects."""
        self._own_user = user

    def set_db(self, db, group_id: str) -> None:
        """Set DB connection and group_id for history sync handlers."""
        self._db = db
        self._group_id = group_id

    def stop(self) -> None:
        self._running = False
        self._cmd_queue.put({"cmd": "stop"})

    def start_in_thread(self) -> None:
        t = threading.Thread(target=self._run, daemon=True, name="P2PNetwork")
        t.start()

    def _run(self) -> None:
        try:
            import trio

            trio.run(self._main)
        except Exception as e:
            logger.error("P2P thread crashed: %s", e)

    async def _main(self) -> None:
        import trio

        try:
            listen_addrs = self._create_node()
        except Exception as e:
            logger.error("P2P node creation failed: %s", e)
            self.callbacks.on_status_changed(False, "offline-mode")
            return
        assert self._host is not None
        assert self._pubsub is not None
        assert self._router is not None
        try:
            from libp2p.tools.async_service import background_trio_service

            # host.run() is an async context manager owning the host's whole
            # lifetime (listeners, mDNS, bootstrap) — everything that needs
            # the host alive must run inside this block. Pubsub.run() likewise
            # needs to be driven through the async_service manager (plain
            # nursery.start_soon(self._pubsub.run) leaves self._pubsub._manager
            # unset -> AttributeError as soon as it tries to schedule a task).
            async with self._host.run(listen_addrs):
                if not self._host.get_addrs():
                    raise OSError(f"cannot listen on port {self._port}")
                await self._finish_start_node()
                # Pubsub doesn't start its router: without the router's own
                # heartbeat no peer ever gets into the mesh, so nothing that
                # is published would leave this device.
                async with (
                    background_trio_service(self._pubsub),
                    background_trio_service(self._router),
                    trio.open_nursery() as nursery,
                ):
                    nursery.start_soon(self._receive_loop)
                    nursery.start_soon(self._peer_poll_loop)
                    nursery.start_soon(self._reconnect_loop)
                    nursery.start_soon(self._lan_discovery)
                    if self._internet_discovery:
                        nursery.start_soon(self._run_internet_discovery)
                    nursery.start_soon(self._cleanup_stale_tmp)
                    await self._cmd_loop()  # returns on "stop"
                    nursery.cancel_scope.cancel()
        except Exception as e:
            logger.error("P2P nursery error: %s", e)
        finally:
            self._running = False
            self.callbacks.on_status_changed(False, "")

    def _create_node(self) -> list:
        """Creates the host + pubsub (no I/O yet). Returns listen_addrs for host.run()."""
        from libp2p import new_host
        from libp2p.crypto.secp256k1 import create_new_key_pair
        from libp2p.custom_types import TProtocol
        from libp2p.pubsub.gossipsub import PROTOCOL_ID_V11, GossipSub
        from libp2p.pubsub.pubsub import Pubsub

        self._port = pick_port()
        listen_addrs = _build_listen_addrs(self._port)
        self._host = new_host(key_pair=create_new_key_pair(), listen_addrs=listen_addrs)

        self._host.set_stream_handler(TProtocol(FILE_PROTOCOL), self._file_serve_handler)
        self._host.set_stream_handler(TProtocol(HISTORY_PROTOCOL), self._history_serve_handler)

        # Standard GossipSub v1.1 parameters. The heartbeat adds new peers to the
        # mesh; with the library's default of 120 s they'd get no live updates
        # for up to two minutes after connecting.
        gossipsub = GossipSub(
            protocols=[PROTOCOL_ID_V11],
            degree=6,
            degree_low=4,
            degree_high=12,
            heartbeat_interval=1,
        )
        self._router = gossipsub
        self._pubsub = Pubsub(self._host, gossipsub)
        return listen_addrs

    async def _finish_start_node(self) -> None:
        """Called once host.run(listen_addrs) has finished bringing the host up."""
        assert self._host is not None
        assert self._pubsub is not None

        peer_id = self._host.get_id().to_string()
        self._running = True
        listen_str = ", ".join(str(a) for a in self._host.get_addrs())
        logger.info("Listening on: %s", listen_str)
        logger.info("P2P node started: %s  topic: %s", peer_id, self.topic_id)

        self._sub = await self._pubsub.subscribe(self.topic_id)
        self.callbacks.on_status_changed(True, peer_id)

    # ------------------------------------------------------------------
    # Finding and connecting peers
    # ------------------------------------------------------------------

    def _on_peer_found(self, info: PeerInfo) -> None:
        """A discovery found a possible group member. Called from any thread."""
        self._cmd_queue.put({"cmd": "dial", "info": info})

    async def _lan_discovery(self) -> None:
        import trio

        from discovery import LanDiscovery

        assert self._host is not None
        lan = LanDiscovery(str(self._host.get_id()), self._port, self.topic_id, self._on_peer_found)
        try:
            await trio.to_thread.run_sync(lan.start)
            await trio.sleep_forever()
        except Exception as e:
            logger.warning("mDNS discovery not available: %s", e)
        finally:
            with trio.CancelScope(deadline=trio.current_time() + 5, shield=True):
                await trio.to_thread.run_sync(lan.stop, abandon_on_cancel=True)  # type: ignore[call-arg]

    async def _run_internet_discovery(self) -> None:
        from discovery import InternetDiscovery, group_dht_key

        assert self._host is not None
        try:
            key = group_dht_key(self._group_key, self.topic_id)
            await InternetDiscovery(
                self._host, self._port, key, self._on_peer_found, lambda: not self._peers
            ).run()
        except Exception as e:
            logger.error("Internet discovery stopped: %s", repr(e))

    async def _dial(self, info: PeerInfo) -> bool:
        """Connects to a peer, trying its addresses one by one."""
        import trio
        from libp2p.peer.peerinfo import PeerInfo

        assert self._host is not None
        pid = str(info.peer_id)
        if info.peer_id == self._host.get_id() or pid in self._dialing:
            return False
        self._dialing.add(pid)
        try:
            for addr in info.addrs:
                if info.peer_id in self._host.get_connected_peers():
                    break
                with trio.move_on_after(CONNECT_TIMEOUT):
                    try:
                        self._host.get_peerstore().clear_addrs(info.peer_id)
                        await self._host.connect(PeerInfo(info.peer_id, [addr]))
                        self._known_addrs[pid] = [
                            addr,
                            *(a for a in info.addrs if a != addr),
                        ]
                        logger.info("Connected to %s at %s", pid[:20], addr)
                    except Exception as e:
                        logger.debug("Cannot connect to %s at %s: %s", pid[:20], addr, e)
            return info.peer_id in self._host.get_connected_peers()
        finally:
            self._dialing.discard(pid)

    async def _reconnect_loop(self) -> None:
        """Gets group peers back after a lost connection."""
        import trio
        from libp2p.peer.id import ID
        from libp2p.peer.peerinfo import PeerInfo

        failed: dict[str, int] = {}
        while True:
            await trio.sleep(RECONNECT_INTERVAL)
            for pid, addrs in list(self._known_addrs.items()):
                if pid in self._peers:
                    failed.pop(pid, None)
                elif not await self._dial(PeerInfo(ID.from_base58(pid), addrs)):
                    failed[pid] = failed.get(pid, 0) + 1
                    if failed[pid] >= RECONNECT_ATTEMPTS:
                        # A restarted app has a new peer id and never comes back
                        self._known_addrs.pop(pid, None)
                        failed.pop(pid)

    # ------------------------------------------------------------------
    # Peer poll loop
    # ------------------------------------------------------------------

    def _connected_group_peers(self) -> set[str]:
        """Connected peers subscribed to our topic; DHT nodes and members of
        other groups don't count."""
        assert self._host is not None
        assert self._pubsub is not None
        members = self._pubsub.peer_topics.get(self.topic_id, set())
        return {str(pid) for pid in self._host.get_connected_peers() if pid in members}

    async def _peer_poll_loop(self) -> None:
        import trio

        assert self._host is not None
        logger.info("Peer poll loop started")
        while self._running:
            await trio.sleep(2)
            try:
                current = self._connected_group_peers()

                for pid_str in current - self._peers:
                    self._peers.add(pid_str)
                    self.callbacks.on_peer_connected(pid_str)
                    self._cmd_queue.put({"cmd": "req_history_from", "peer_id": pid_str})
                    self._cmd_queue.put({"cmd": "announce_member"})
                    logger.info("Group peer connected: %s", pid_str[:20])

                for pid_str in self._peers - current:
                    self._peers.discard(pid_str)
                    self.callbacks.on_peer_disconnected(pid_str)
                    logger.info("Group peer disconnected: %s", pid_str[:20])

            except Exception as e:
                logger.debug("Peer poll loop error: %s", e)

    # ------------------------------------------------------------------
    # GossipSub receive loop
    # ------------------------------------------------------------------

    async def _receive_loop(self) -> None:
        import trio

        while self._running and self._sub is not None:
            try:
                with trio.move_on_after(1.0):
                    msg = await self._sub.get()
                    if msg is not None:
                        await self._dispatch(msg)
            except Exception as e:
                logger.error("Receive loop error: %s", e)

    def _decrypt_and_verify(
        self, data_hex: str, record_type, pubkey_field: str = "author_pubkey"
    ) -> object | None:
        """
        Decrypts an encrypted wire record and verifies its Ed25519 signature.
        Returns the model object on success, None on any failure.
        This happens before any callback is invoked — tampered or wrong-key
        packets never reach the DB.
        """
        from crypto import decrypt_record, verify_record

        try:
            blob = bytes.fromhex(data_hex)
            record = decrypt_record(blob, self._group_key, record_type)
            if record is None:
                logger.warning("Decryption failed for %s", record_type.__name__)
                return None
            pubkey = getattr(record, pubkey_field, None)
            if not pubkey:
                logger.warning(
                    "Missing pubkey field '%s' on %s", pubkey_field, record_type.__name__
                )
                return None
            if not verify_record(record, pubkey):
                return None
            if not self._is_acceptable(record):
                logger.warning(
                    "Rejected %s %s", record_type.__name__, getattr(record, "id", "")[:8]
                )
                return None
            return record
        except Exception as e:
            logger.warning("decrypt_and_verify(%s): %s", record_type.__name__, repr(e))
            return None

    def _is_acceptable(self, record) -> bool:
        """
        Checks beyond the record's own signature: it must belong to this group,
        its id (and for splits and attachments also the expense's id) must have
        been issued by its author, and an expense's embedded splits (not covered
        by the expense signature) must be signed by the same author for exactly
        this version.
        """
        from crypto import verify_record
        from models import Attachment, Expense, Split, User, is_id_of_author

        if getattr(record, "group_id", self._group_id) != self._group_id:
            return False
        if isinstance(record, User):  # identified by public key, has no id
            return True
        author = record.author_pubkey
        if not is_id_of_author(record.id, author):
            return False
        if isinstance(record, Split | Attachment) and not is_id_of_author(
            record.belongs_to, author
        ):
            return False
        if isinstance(record, Attachment):
            return is_valid_sha256(record.sha256)
        if isinstance(record, Expense):
            return all(
                s.belongs_to == record.id
                and is_id_of_author(s.id, record.author_pubkey)
                and s.author_pubkey == record.author_pubkey
                and s.lamport_clock == record.lamport_clock
                and verify_record(s, s.author_pubkey)
                for s in record.splits
            )
        return True

    async def _dispatch(self, msg) -> None:
        from models import Attachment, Expense, Settlement, Split, User, UserComment

        try:
            packet = json.loads(msg.data.decode())
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            logger.warning("Malformed packet: %s", e)
            return

        ptype = packet.get("type", "")
        logger.debug(
            "GossipSub recv: type=%s id=%s", ptype, packet.get("id", packet.get("pubkey", "-"))[:8]
        )

        try:
            if ptype == "expense":
                rec = self._decrypt_and_verify(packet["data"], Expense)
                if rec:
                    self.callbacks.on_expense_received(rec)

            elif ptype == "split":
                rec = self._decrypt_and_verify(packet["data"], Split)
                if rec:
                    self.callbacks.on_split_received(rec)

            elif ptype == "settlement":
                rec = self._decrypt_and_verify(packet["data"], Settlement)
                if rec:
                    self.callbacks.on_settlement_received(rec)

            elif ptype == "comment":
                rec = self._decrypt_and_verify(packet["data"], UserComment)
                if rec:
                    self.callbacks.on_comment_received(rec)

            elif ptype == "attachment":
                rec = self._decrypt_and_verify(packet["data"], Attachment)
                if rec:
                    self.callbacks.on_attachment_received(rec)

            elif ptype == "user":
                # User packets are plaintext — signed but not encrypted
                from crypto import _verify

                user = User.from_wire_dict(packet["user_data"])
                if self._is_acceptable(user) and _verify(
                    user.canonical_bytes(), packet.get("signature", ""), user.public_key
                ):
                    self.callbacks.on_user_received(user)
                else:
                    logger.warning(
                        "Invalid signature or group on user packet %s", user.public_key[:12]
                    )
            else:
                logger.debug("Unknown packet type: %s", ptype)

        except Exception as e:
            logger.warning("Dispatch error (%s): %s", ptype, repr(e))

    # ------------------------------------------------------------------
    # Command loop
    # ------------------------------------------------------------------

    async def _cmd_loop(self) -> None:
        import trio

        async with trio.open_nursery() as nursery:
            while self._running:
                try:
                    cmd = self._cmd_queue.get_nowait()

                    if cmd["cmd"] == "stop":
                        self._running = False
                        nursery.cancel_scope.cancel()
                        return

                    elif cmd["cmd"] == "publish":
                        if self._pubsub:
                            nursery.start_soon(self._pubsub.publish, self.topic_id, cmd["data"])

                    elif cmd["cmd"] == "req_file":
                        nursery.start_soon(self._download_file_all_peers, cmd["sha256"])

                    elif cmd["cmd"] == "req_history_from":
                        nursery.start_soon(self._request_history, cmd["peer_id"])

                    elif cmd["cmd"] == "announce_member":
                        if self._own_user and self._pubsub:
                            nursery.start_soon(self._publish_user_announce)

                    elif cmd["cmd"] == "req_history_all":
                        for pid in list(self._peers):
                            nursery.start_soon(self._request_history, pid)

                    elif cmd["cmd"] == "push_delta":
                        nursery.start_soon(self._push_delta, cmd["peer_id"], cmd["server_map"])

                    elif cmd["cmd"] == "connect":
                        nursery.start_soon(self._connect_addr, cmd["addr"])

                    elif cmd["cmd"] == "dial":
                        nursery.start_soon(self._dial, cmd["info"])

                except _queue.Empty:
                    await trio.sleep(0.05)
                except Exception as e:
                    logger.error("Command loop error: %s", e)
                    await trio.sleep(0.1)
            nursery.cancel_scope.cancel()

    # ------------------------------------------------------------------
    # GossipSub — publish
    # ------------------------------------------------------------------

    def _publish_raw(self, data: bytes) -> None:
        if self._running:
            self._cmd_queue.put({"cmd": "publish", "data": data})

    def _make_packet(self, ptype: str, record, **extra) -> bytes:
        """Encrypt record and wrap in a GossipSub packet."""
        from crypto import encrypt_record

        blob = encrypt_record(record, self._group_key)
        pkt = {"type": ptype, "id": record.id, "timestamp": record.timestamp, "data": blob.hex()}
        pkt.update(extra)
        return json.dumps(pkt).encode()

    def publish_expense(self, expense) -> None:
        self._publish_raw(self._make_packet("expense", expense))

    def publish_splits(self, splits: list) -> None:
        for s in splits:
            self._publish_raw(self._make_packet("split", s))

    def publish_settlement(self, settlement) -> None:
        self._publish_raw(self._make_packet("settlement", settlement))

    def publish_comment(self, comment) -> None:
        self._publish_raw(self._make_packet("comment", comment, belongs_to=comment.belongs_to))

    def publish_attachment(self, attachment) -> None:
        self._publish_raw(
            self._make_packet("attachment", attachment, belongs_to=attachment.belongs_to)
        )

    async def _publish_user_announce(self) -> None:
        """User announce is plaintext + Ed25519 signed (not SecretBox encrypted)."""
        assert self._pubsub is not None
        user = self._own_user
        if user is None:
            return
        try:
            pkt = {"type": "user", "user_data": user.to_wire_dict(), "signature": user.signature}
            await self._pubsub.publish(self.topic_id, json.dumps(pkt).encode())
        except Exception as e:
            logger.warning("User announce failed: %s", e)

    def publish_member(self, user: User) -> None:
        """Announces the own member record now, e.g. after changing the name."""
        self.set_own_user(user)
        self._cmd_queue.put({"cmd": "announce_member"})

    # ------------------------------------------------------------------
    # File Transfer — Serving
    # ------------------------------------------------------------------

    async def _file_serve_handler(self, stream) -> None:
        try:
            sha256 = (await stream.read(64)).decode()
            if not is_valid_sha256(sha256):
                logger.warning("File request with invalid hash refused")
                return
            from storage import STORAGE_DIR, attachment_in_group

            if not self._db or not attachment_in_group(self._db, sha256, self._group_id):
                logger.warning("File %s is not part of this group, refused", sha256[:12])
                return
            path = Path(STORAGE_DIR) / sha256
            if not path.exists():
                return
            from crypto import encrypt_chunk

            with path.open("rb") as f:
                while chunk := f.read(CHUNK_SIZE):
                    frame = encrypt_chunk(chunk, self._group_key)
                    await stream.write(len(frame).to_bytes(4, "big") + frame)
            await stream.write(b"\x00\x00\x00\x00")  # EOF sentinel
            logger.info("Served file %s", sha256[:12])
        except Exception as e:
            logger.error("File serve error: %s", repr(e))
        finally:
            with contextlib.suppress(Exception):
                await stream.close()

    # ------------------------------------------------------------------
    # File Transfer — Downloading
    # ------------------------------------------------------------------

    async def _download_file_all_peers(self, sha256: str) -> None:
        if not is_valid_sha256(sha256):
            logger.warning("Not requesting file with invalid hash")
            return
        for pid in list(self._peers):
            ok = await self._download_file(pid, sha256)
            if ok:
                return
        logger.warning("File %s unavailable from any of %d peers", sha256[:12], len(self._peers))

    async def _download_file(self, peer_id_str: str, sha256: str) -> bool:
        import trio

        from storage import STORAGE_DIR

        assert self._host is not None
        temp = Path(STORAGE_DIR) / (sha256 + ".tmp")

        for attempt in range(DOWNLOAD_RETRIES):
            if attempt > 0:
                wait = RETRY_BACKOFF[min(attempt - 1, len(RETRY_BACKOFF) - 1)]
                logger.info(
                    "File %s: attempt %d/%d in %ds...",
                    sha256[:12],
                    attempt + 1,
                    DOWNLOAD_RETRIES,
                    wait,
                )
                await trio.sleep(wait)

            try:
                from libp2p.custom_types import TProtocol
                from libp2p.peer.id import ID as PeerID

                with trio.move_on_after(15) as cs:
                    stream = await self._host.new_stream(
                        PeerID.from_base58(peer_id_str), [TProtocol(FILE_PROTOCOL)]
                    )
                if cs.cancelled_caught:
                    logger.warning("File stream open timeout for %s", sha256[:12])
                    continue
            except Exception as e:
                logger.warning("Cannot open file stream to %s: %s", peer_id_str[:12], repr(e))
                continue

            try:
                from crypto import decrypt_chunk

                h = hashlib.sha256()
                await stream.write(sha256.encode())

                with temp.open("wb") as f:
                    buf = b""
                    complete = False
                    # Stop at the sentinel: reading on raises StreamEOF once
                    # the server has closed the stream.
                    while not complete:
                        with trio.move_on_after(30) as cancel:
                            try:
                                data = await stream.read(CHUNK_SIZE + 200)
                            except TypeError:
                                # Older libp2p versions used a max_size kwarg instead.
                                data = await stream.read(max_size=CHUNK_SIZE + 200)  # type: ignore[call-arg]
                        if cancel.cancelled_caught:
                            raise TimeoutError("chunk timeout after 30s")
                        if not data:
                            break
                        buf += data
                        while len(buf) >= 4:
                            frame_len = int.from_bytes(buf[:4], "big")
                            if frame_len == 0:  # EOF sentinel
                                complete = True
                                break
                            if len(buf) < 4 + frame_len:
                                break
                            frame = buf[4 : 4 + frame_len]
                            buf = buf[4 + frame_len :]
                            plain = decrypt_chunk(frame, self._group_key)
                            f.write(plain)
                            h.update(plain)

                if h.hexdigest() == sha256:
                    temp.rename(Path(STORAGE_DIR) / sha256)
                    self.callbacks.on_file_received(sha256)
                    logger.info("File %s downloaded (attempt %d)", sha256[:12], attempt + 1)
                    return True

                logger.warning(
                    "Hash mismatch for %s (attempt %d/%d)",
                    sha256[:12],
                    attempt + 1,
                    DOWNLOAD_RETRIES,
                )
                if temp.exists():
                    temp.unlink()

            except Exception as e:
                logger.warning(
                    "Download error %s attempt %d: %s", sha256[:12], attempt + 1, repr(e)
                )
                if temp.exists():
                    temp.unlink()
            finally:
                with contextlib.suppress(Exception):
                    await stream.close()

        logger.error("File %s failed after %d attempts", sha256[:12], DOWNLOAD_RETRIES)
        return False

    # ------------------------------------------------------------------
    # Misc async helpers
    # ------------------------------------------------------------------

    async def _ask_peer_id(self, addr) -> str:
        """
        Finds out who listens at an address given without a peer id.

        libp2p only dials peers whose id it knows. So we dial a made-up one:
        the handshake fails, and the error names the id the other side proved.
        A single attempt, since host.connect() would retry the "failure".
        """
        import trio
        from libp2p.crypto.secp256k1 import create_new_key_pair
        from libp2p.peer.id import ID

        assert self._host is not None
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

        assert self._host is not None
        error = ""
        try:
            base, _, peer_id = parse_peer_address(address).partition("/p2p/")
            addr = _ma.Multiaddr(base)
            info = PeerInfo(ID.from_base58(peer_id or await self._ask_peer_id(addr)), [addr])
            if info.peer_id == self._host.get_id():
                error = "this is your own address"
            elif not await self._dial(info):
                error = "no connection possible"
        except Exception as e:
            error = str(e) or repr(e)
        if error:
            logger.warning("Manual connect to %s failed: %s", address, error)
        self.callbacks.on_connect_result(address, error)

    async def _cleanup_stale_tmp(self) -> None:
        from storage import STORAGE_DIR

        try:
            removed = 0
            for path in Path(STORAGE_DIR).iterdir():
                if path.suffix == ".tmp":
                    try:
                        path.unlink()
                        removed += 1
                    except OSError:
                        pass
            if removed:
                logger.info("Startup cleanup: %d stale .tmp removed", removed)
        except Exception as e:
            logger.warning("Startup .tmp cleanup failed: %s", e)

    # ------------------------------------------------------------------
    # History Sync — Serving (delta via Lamport maps)
    # ------------------------------------------------------------------

    def _row_to_wire(self, row, ptype: str) -> bytes | None:
        """
        Converts a sqlite3.Row to an encrypted wire packet.
        Returns None if encryption fails.
        is_stored is excluded for attachments (local-only field).
        """
        from crypto import encrypt_record
        from models import Attachment, Expense, Settlement, Split, User, UserComment

        TYPE_MAP = {
            "expense": Expense.from_wire_dict,
            "settlement": Settlement.from_wire_dict,
            "comment": UserComment.from_wire_dict,
            "attachment": Attachment.from_wire_dict,
            "split": Split.from_wire_dict,
            "user": User.from_wire_dict,
        }
        from_wire_dict = TYPE_MAP.get(ptype)
        if not from_wire_dict:
            return None
        try:
            d = dict(row)
            # Remove local-only fields before serializing
            d.pop("is_stored", None)
            record = from_wire_dict(d)
            return encrypt_record(record, self._group_key)
        except Exception as e:
            logger.warning("Row→wire failed (%s): %s", ptype, e)
            return None

    async def _history_serve_handler(self, stream) -> None:
        """
        Delta history sync.

        Request:  JSON {"topic": str, "known": {table: {id: lamport}, ...}} + newline
        Response: line-delimited JSON, blank line = EOF
                  Last record before EOF: {"type":"lamport_map","map":{...}}
        """
        import trio

        try:
            with trio.fail_after(30):
                req_raw = await _read_line(stream)
            req = json.loads(req_raw.decode())
            topic = req.get("topic", "")

            if topic != self.topic_id:
                logger.debug("History: wrong topic, ignoring")
                return

            if not self._db:
                logger.warning("History: no DB connection, cannot serve")
                await stream.write(b"\n")
                return

            from storage import get_lamport_map, get_records_unknown_to

            known = req.get("known", {})
            delta = get_records_unknown_to(self._db, known, self._group_id)
            sent = 0

            type_map = [
                ("expense", "expenses"),
                ("settlement", "settlements"),
                ("comment", "comments"),
                ("split", "splits"),
                ("attachment", "attachments"),
            ]

            for ptype, table_key in type_map:
                for row in delta.get(table_key, []):
                    blob = self._row_to_wire(row, ptype)
                    if blob is None:
                        continue
                    extra: dict = {}
                    if ptype in ("comment", "split", "attachment"):
                        extra["belongs_to"] = row["belongs_to"]
                    line = (
                        json.dumps(
                            {
                                "type": ptype,
                                "id": row["id"],
                                "timestamp": row["timestamp"],
                                "data": blob.hex(),
                                **extra,
                            }
                        )
                        + "\n"
                    )
                    await _write_all(stream, line.encode())
                    sent += 1

            # Users: plaintext + signed, composite key in id field
            for row in delta.get("users", []):
                d = dict(row)
                line = (
                    json.dumps(
                        {
                            "type": "user",
                            "id": f"{d['public_key']}:{d['group_id']}",
                            "timestamp": d["timestamp"],
                            "user_data": d,
                            "signature": d["signature"],
                        }
                    )
                    + "\n"
                )
                await _write_all(stream, line.encode())
                sent += 1

            # Send own lamport map for bidirectional delta
            my_map = get_lamport_map(self._db, self._group_id)
            map_line = json.dumps({"type": "lamport_map", "map": my_map}) + "\n"
            await _write_all(stream, map_line.encode())

            await stream.write(b"\n")  # EOF
            logger.info("History: served %d records", sent)

        except Exception as e:
            logger.error("History serve error: %s", repr(e))
        finally:
            with contextlib.suppress(Exception):
                await stream.close()

    # ------------------------------------------------------------------
    # History Sync — Requesting
    # ------------------------------------------------------------------

    async def _request_history(self, peer_id_str: str) -> None:
        if not await self._fetch_history(peer_id_str):
            self.callbacks.on_history_failed(peer_id_str)

    async def _fetch_history(self, peer_id_str: str) -> bool:
        """Returns whether the peer's answer arrived completely."""
        import trio

        from models import Attachment, Expense, Settlement, Split, User, UserComment

        assert self._host is not None
        try:
            from libp2p.custom_types import TProtocol
            from libp2p.peer.id import ID as PeerID

            with trio.move_on_after(15) as cs:
                stream = await self._host.new_stream(
                    PeerID.from_base58(peer_id_str), [TProtocol(HISTORY_PROTOCOL)]
                )
            if cs.cancelled_caught:
                logger.warning("History stream timeout to %s", peer_id_str[:12])
                return False
        except Exception as e:
            logger.debug("Cannot open history stream to %s: %s", peer_id_str[:12], e)
            return False

        try:
            from storage import get_lamport_map

            if not self._db:
                logger.warning("History request: no DB connection")
                return False
            my_map = get_lamport_map(self._db, self._group_id)
            req = json.dumps({"topic": self.topic_id, "known": my_map})
            await _write_all(stream, req.encode() + b"\n")

            buf = b""
            counts = dict.fromkeys(
                ("expenses", "settlements", "comments", "splits", "attachments", "users"), 0
            )
            server_map = None

            while True:
                with trio.move_on_after(30) as cancel:
                    chunk = await stream.read(CHUNK_SIZE)
                if cancel.cancelled_caught or not chunk:
                    break
                buf += chunk

                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    if not line.strip():  # EOF
                        self.callbacks.on_history_synced(counts)
                        if server_map:
                            self._cmd_queue.put(
                                {
                                    "cmd": "push_delta",
                                    "peer_id": peer_id_str,
                                    "server_map": server_map,
                                }
                            )
                        return True

                    try:
                        pkt = json.loads(line.decode())
                        ptype = pkt.get("type", "")

                        if ptype == "lamport_map":
                            server_map = pkt.get("map", {})
                            continue

                        if ptype == "user":
                            from crypto import _verify

                            ud = pkt.get("user_data", {})
                            user = User.from_wire_dict(ud)
                            if self._is_acceptable(user) and _verify(
                                user.canonical_bytes(), pkt.get("signature", ""), user.public_key
                            ):
                                self.callbacks.on_user_received(user)
                                counts["users"] += 1
                            continue

                        TYPE_MAP = {
                            "expense": (Expense, "expenses"),
                            "settlement": (Settlement, "settlements"),
                            "comment": (UserComment, "comments"),
                            "split": (Split, "splits"),
                            "attachment": (Attachment, "attachments"),
                        }
                        if ptype in TYPE_MAP:
                            cls, key = TYPE_MAP[ptype]
                            rec = self._decrypt_and_verify(pkt["data"], cls)
                            if rec:
                                dispatch = {
                                    "expense": self.callbacks.on_expense_received,
                                    "settlement": self.callbacks.on_settlement_received,
                                    "comment": self.callbacks.on_comment_received,
                                    "split": self.callbacks.on_split_received,
                                    "attachment": self.callbacks.on_attachment_received,
                                }[ptype]
                                dispatch(rec)
                                counts[key] += 1

                    except Exception as e:
                        logger.warning("History parse error: %s", e)

            # What did arrive is already stored, record by record
            logger.warning("History from %s ended early: %s", peer_id_str[:12], counts)

        except Exception as e:
            logger.error("History request error from %s: %s", peer_id_str[:12], e)
        finally:
            with contextlib.suppress(Exception):
                await stream.close()
        return False

    # ------------------------------------------------------------------
    # Push delta back to server
    # ------------------------------------------------------------------

    async def _push_delta(self, peer_id_str: str, server_map: dict) -> None:
        """
        After history sync the server sends its lamport map.
        We compute what the server is missing and push it back via GossipSub.
        """
        import trio

        assert self._pubsub is not None
        from storage import get_records_unknown_to

        if not self._db:
            return

        delta = get_records_unknown_to(self._db, server_map, self._group_id)
        to_push: list[bytes] = []

        type_map = [
            ("expense", "expenses"),
            ("settlement", "settlements"),
            ("comment", "comments"),
            ("split", "splits"),
            ("attachment", "attachments"),
        ]

        for ptype, key in type_map:
            for row in delta.get(key, []):
                blob = self._row_to_wire(row, ptype)
                if blob is None:
                    continue
                extra: dict = {}
                if ptype in ("comment", "split", "attachment"):
                    extra["belongs_to"] = row["belongs_to"]
                pkt = json.dumps(
                    {
                        "type": ptype,
                        "id": row["id"],
                        "timestamp": row["timestamp"],
                        "data": blob.hex(),
                        **extra,
                    }
                ).encode()
                to_push.append(pkt)

        for row in delta.get("users", []):
            d = dict(row)
            pkt = json.dumps(
                {
                    "type": "user",
                    "id": f"{d['public_key']}:{d['group_id']}",
                    "timestamp": d["timestamp"],
                    "user_data": d,
                    "signature": d["signature"],
                }
            ).encode()
            to_push.append(pkt)

        if not to_push:
            logger.debug("Delta push: server %s already up to date", peer_id_str[:12])
            return

        for pkt in to_push:
            try:
                await self._pubsub.publish(self.topic_id, pkt)
                await trio.sleep(0.05)
            except Exception as e:
                logger.warning("Delta push error: %s", e)

        logger.info("Delta push: sent %d records to %s", len(to_push), peer_id_str[:12])

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def request_file(self, sha256: str) -> None:
        if self._running:
            self._cmd_queue.put({"cmd": "req_file", "sha256": sha256})

    def request_history_from_all(self) -> None:
        if self._running:
            self._cmd_queue.put({"cmd": "req_history_all"})

    def connect_to_peer(self, multiaddr_str: str) -> None:
        if self._running:
            self._cmd_queue.put({"cmd": "connect", "addr": multiaddr_str})

    @property
    def is_online(self) -> bool:
        return self._running and self._host is not None

    @property
    def peer_id(self) -> str | None:
        return self._host.get_id().to_string() if self._host else None

    @property
    def port(self) -> int:
        """The TCP port this node listens on (0 before it has started)."""
        return self._port

    @property
    def peer_count(self) -> int:
        return len(self._peers)

    def known_peers(self) -> list[str]:
        return list(self._peers)
