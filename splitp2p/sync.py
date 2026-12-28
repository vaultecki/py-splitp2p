# Copyright 2025 ecki
# SPDX-License-Identifier: Apache-2.0

"""
The sync protocol as a state machine, a port of sync.rs of the Rust version.

It never waits and knows no sockets: every call changes the state and leaves
actions behind. All message bytes here are sealed; whoever cannot seal them
does not have the group secret.

How two devices become equal: both greet each other with a checksum of their
records (Hello). If they differ, each asks for a summary of the other's records
(GetSummary) and fetches what is newer there (GetRecords). New records are also
pushed to all connected devices at once (PushRecords). Peers are identified by
the bytes of their peer id.

Public relays cut a connection after about 128 KiB. So over them messages with
records are small, which saves what has arrived so far, and files wait for a
direct connection.
"""

from __future__ import annotations

import itertools
import logging
from collections import deque
from collections.abc import Hashable, Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from splitp2p.crypto import CryptoError, sign_member_proof, verify_member_proof
from splitp2p.messages import (
    MAX_BLOB_PIECE,
    Blob,
    GetBlob,
    GetRecords,
    GetSummary,
    Hello,
    NotFound,
    PushAck,
    PushRecords,
    Records,
    Request,
    Response,
    Summary,
    decode_request,
    decode_response,
    encode_message,
)
from splitp2p.records import Attachment, Record, RecordKey, ValidationError, version_of
from splitp2p.storage import Outcome, Store, StoreError, now_ms
from splitp2p.wire import DecodeError

if TYPE_CHECKING:
    from nacl.signing import SigningKey

    from splitp2p.attachments import FileStore
    from splitp2p.state import GroupState

logger = logging.getLogger(__name__)

HELLO_INTERVAL = 60  # seconds, like all times here
HELLO_SOON = 5  # after a push that did not fit into the queue
STRANGER_LIMIT = 30  # without a common group the connection is closed
STRANGER_MARGIN = 5
# Longer than the timeout of the network layer, which may drop a request silently
REQUEST_LIMIT = 35
MAX_IN_FLIGHT = 8
MAX_EARLY_IN_FLIGHT = 4  # until the peer accepted a greeting
MAX_QUEUED = 64
MAX_SUMMARY = 32 * 1024
MAX_ENVELOPES = 1024 * 1024
MAX_RELAYED_ENVELOPES = 32 * 1024
MAX_SUMMARY_ENTRIES = 50_000  # a group cannot hold more
MAX_REMEMBERED = 10_000
MAX_DOWNLOADS = 2
RETRY_FILE = 60  # before asking the same peer for the same file again

_NO_DIGEST = bytes(32)


# ---------------------------------------------------------------------------
# What the state machine asks for
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SendRequest:
    """Send and later call Sync.response() with the same tag."""

    peer: bytes
    tag: int
    data: bytes = field(repr=False)


@dataclass(frozen=True)
class Disconnect:
    """Close the connection to a device without a common group, if it is still
    open, and leave the device alone for a while."""

    peer: bytes


@dataclass(frozen=True)
class Changed:
    """Records of the group changed, or the group was added or deleted."""

    group: bytes


@dataclass(frozen=True)
class Synced:
    """Both devices have the same records."""

    group: bytes
    peer: bytes


@dataclass(frozen=True)
class PeersChanged:
    group: bytes


@dataclass(frozen=True)
class GroupFull:
    """There is no room for a received record."""

    group: bytes


@dataclass(frozen=True)
class OwnReplaced:
    """A received version replaced own content."""

    group: bytes
    key: RecordKey


@dataclass(frozen=True)
class FileReceived:
    group: bytes
    hash: bytes


Event = Changed | Synced | PeersChanged | GroupFull | OwnReplaced | FileReceived
Action = SendRequest | Disconnect | Event


@dataclass(frozen=True)
class GroupStatus:
    # Connected devices of the group and the member behind each, if proven
    peers: tuple[tuple[bytes, bytes | None], ...] = ()
    last_sync: int | None = None  # unix ms, when two devices were last equal
    relayed: int = 0  # how many of them are only connected through a relay


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------


class _Recent[T: Hashable]:
    """A set that forgets its oldest entries."""

    def __init__(self) -> None:
        self._items: dict[T, None] = {}

    def add(self, item: T) -> None:
        self._items[item] = None
        if len(self._items) > MAX_REMEMBERED:
            del self._items[next(iter(self._items))]

    def __contains__(self, item: T) -> bool:
        return item in self._items


@dataclass(frozen=True)
class _Claim:
    """A version some peer claims to have."""

    key: RecordKey
    rev: int
    hash8: bytes


@dataclass
class _Pass:
    """One run through the summary of a peer."""

    digest: bytes  # what the peer had when it last greeted
    outdated: bool = False  # the peer got something new in the meantime
    after: RecordKey | None = None
    more: bool = False
    entries: int = 0
    wanted: list[_Claim] = field(default_factory=list)
    got_new: bool = False


@dataclass
class _Session:
    """What is known about one peer in one group."""

    next_hello: float
    active: bool = False  # a valid greeting arrived: a device of the group
    blocked: bool = False  # a wrong proof arrived; until the connection ends
    member: bytes | None = None
    hello_pending: bool = False
    hello_again: bool = False  # something changed after the pending greeting
    current: _Pass | None = None
    failed: _Recent[_Claim] = field(default_factory=_Recent)  # announced, never delivered


@dataclass
class _Peer:
    since: float
    relayed: bool = False
    greeted: bool = False  # it sent a valid greeting
    accepted: bool = False  # it answered an own greeting, so it accepts more
    sessions: dict[bytes, _Session] = field(default_factory=dict)
    in_flight: int = 0
    queue: deque[tuple[bytes, Request]] = field(default_factory=deque)


@dataclass(frozen=True)
class _Pending:
    peer: bytes
    group: bytes
    request: Request
    nonce: bytes
    deadline: float


@dataclass
class _Group:
    digest: bytes | None = None  # None after a change
    missing: dict[bytes, Attachment] | None = None  # files to fetch, None after a change
    last_sync: int | None = None
    # Signed by the author but invalid, whoever delivers it
    rejected: _Recent[tuple[bytes, bytes]] = field(default_factory=_Recent)


class Sync:
    """Must be used from one thread only; the store and the files may be shared."""

    def __init__(
        self,
        local: bytes,
        key: SigningKey | None,
        store: Store,
        files: FileStore | None = None,
    ) -> None:
        self._local = local
        self._key = key
        self._store = store
        self._files = files
        self._groups: dict[bytes, _Group] = {}
        self._peers: dict[bytes, _Peer] = {}
        self._pending: dict[int, _Pending] = {}
        self._next_tag = 0
        self._actions: list[Action] = []
        self._downloads: dict[bytes, bytes] = {}  # file hash → peer
        self._not_before: dict[tuple[bytes, bytes], float] = {}  # (peer, file hash) → time
        for info in store.groups():
            self._groups[info.id] = _Group()
            self._digest(info.id)  # so that recheck() notices later changes

    # ------------------------------------------------------------------
    # Input from the network
    # ------------------------------------------------------------------

    def take_actions(self) -> list[Action]:
        actions, self._actions = self._actions, []
        return actions

    def is_connected(self, peer: bytes) -> bool:
        return peer in self._peers

    def is_greeted(self, peer: bytes) -> bool:
        """Whether the peer has shown that it is in a common group."""
        return peer in self._peers and self._peers[peer].greeted

    def connected(self, now: float, peer: bytes, relayed: bool = False) -> None:
        self._peers.setdefault(peer, _Peer(since=now)).relayed = relayed
        for group in list(self._groups):
            self._hello(now, peer, group)

    def is_relayed(self, peer: bytes) -> bool:
        return peer in self._peers and self._peers[peer].relayed

    def set_relayed(self, peer: bytes, relayed: bool) -> None:
        """Whether a connected peer can only be reached through a relay now."""
        state = self._peers.get(peer)
        if state is None or state.relayed == relayed:
            return
        state.relayed = relayed
        # Asking for a file while the peer still saw a relay may have failed
        self._not_before = {k: t for k, t in self._not_before.items() if k[0] != peer}
        for group, session in state.sessions.items():
            if session.active:
                self._actions.append(PeersChanged(group))

    def disconnected(self, now: float, peer: bytes) -> None:
        self._pending = {t: p for t, p in self._pending.items() if p.peer != peer}
        self._downloads = {h: p for h, p in self._downloads.items() if p != peer}
        self._not_before = {k: t for k, t in self._not_before.items() if k[0] != peer}
        state = self._peers.pop(peer, None)
        if state is None:
            return
        # The other side also counts to 30 and may have been faster
        stranger = not any(s.active for s in state.sessions.values())
        if stranger and now + STRANGER_MARGIN >= state.since + STRANGER_LIMIT:
            self._actions.append(Disconnect(peer))
        for group, session in state.sessions.items():
            if session.active:
                self._actions.append(PeersChanged(group))

    def request(self, now: float, peer: bytes, data: bytes) -> bytes | None:
        """The sealed answer to a request. None closes the stream without one
        and without revealing the reason."""
        # Nothing in a message names its group, so try all keys
        for info in self._store.groups():
            try:
                plain = info.keys.open(peer, self._local, data)
                break
            except CryptoError:
                continue
        else:
            return None
        session = self._session(peer, info.id)
        if session and session.blocked:
            return None
        try:
            request = decode_request(plain)
        except DecodeError as e:
            logger.debug("Malformed request: %s", e)
            return None
        response = self._answer(now, peer, info.id, request)
        if response is None:
            return None
        return info.keys.seal(self._local, peer, encode_message(response), data[:24])

    def response(self, now: float, tag: int, data: bytes | None) -> None:
        """The response to a SendRequest, or None if it failed."""
        pending = self._pending.pop(tag, None)
        if pending is None:  # after a timeout or a lost connection
            return
        self._peers[pending.peer].in_flight -= 1
        response = None
        if data is not None and self._store.has_group(pending.group):
            keys = self._store.info(pending.group).keys
            try:
                plain = keys.open(pending.peer, self._local, data, pending.nonce)
                response = decode_response(plain, pending.request)
            except (CryptoError, DecodeError) as e:
                logger.debug("Unusable response: %s", e)
        self._handle_response(now, pending.peer, pending.group, pending.request, response)
        self._pump(now, pending.peer)

    def tick(self, now: float) -> None:
        """To be called about once per second."""
        for tag in [t for t, p in self._pending.items() if p.deadline <= now]:
            self.response(now, tag, None)
        for peer, state in list(self._peers.items()):
            stranger = not any(s.active for s in state.sessions.values())
            if stranger and now >= state.since + STRANGER_LIMIT:
                self._actions.append(Disconnect(peer))
                continue
            for group in [g for g, s in state.sessions.items() if s.next_hello <= now]:
                self._hello(now, peer, group)
        self._start_downloads(now)

    # ------------------------------------------------------------------
    # Input from this device
    # ------------------------------------------------------------------

    def created(self, now: float, record: Record) -> None:
        """An own record was stored. It goes to all devices of the group."""
        group = self._groups.get(record.group)
        if group:
            group.digest = group.missing = None
            self._push(now, record.group, None, [record.to_envelope()])
            self._actions.append(Changed(record.group))

    def recheck(self, now: float) -> None:
        """Must follow every joined or deleted group."""
        stored = {info.id for info in self._store.groups()}
        for group in [g for g in self._groups if g not in stored]:
            del self._groups[group]
            for peer in self._peers.values():
                peer.sessions.pop(group, None)
                peer.queue = deque(item for item in peer.queue if item[0] != group)
            self._actions.append(Changed(group))
        for group in stored - self._groups.keys():
            self._groups[group] = _Group()
            self._actions.append(Changed(group))
            for peer_id in list(self._peers):
                self._hello(now, peer_id, group)

    def greet_all(self, now: float) -> None:
        """Compares with all connected devices now, not only at the next greeting."""
        for peer in list(self._peers):
            for group in list(self._groups):
                self._hello(now, peer, group)
        self._not_before.clear()

    def status(self, group: bytes) -> GroupStatus:
        sessions = [(i, p.sessions.get(group)) for i, p in self._peers.items()]
        state = self._groups.get(group)
        peers = tuple((i, s.member) for i, s in sessions if s and s.active)
        return GroupStatus(
            peers,
            state.last_sync if state else None,
            sum(self._peers[i].relayed for i, _ in peers),
        )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _session(self, peer: bytes, group: bytes) -> _Session | None:
        state = self._peers.get(peer)
        return state.sessions.get(group) if state else None

    def _state(self, group: bytes) -> GroupState | None:
        """Hold the lock of the store while using it."""
        try:
            return self._store.state(group)
        except StoreError:  # deleted a moment ago; recheck() follows
            return None

    def _digest(self, group: bytes) -> bytes | None:
        known = self._groups.get(group)
        if known is None:
            return None
        if known.digest is None:
            with self._store.lock:
                state = self._state(group)
                known.digest = state.digest() if state else None
        return known.digest

    def _greeting(self, group: bytes) -> Hello | None:
        digest = self._digest(group)
        if digest is None:
            return None
        # A key that does not match the profile proves nothing
        if self._key is None or not self._store.can_sign(self._key):
            return Hello(digest)
        proof = sign_member_proof(self._key, group, self._local)
        return Hello(digest, bytes(self._key.verify_key), proof)

    # ------------------------------------------------------------------
    # Sending
    # ------------------------------------------------------------------

    def _hello(self, now: float, peer: bytes, group: bytes) -> None:
        state = self._peers.get(peer)
        if state is None:
            return
        session = state.sessions.setdefault(group, _Session(now))
        session.next_hello = now + HELLO_INTERVAL
        if session.blocked:
            return
        if session.hello_pending:
            session.hello_again = True
            return
        session.hello_pending = True
        # The digest is filled in when the request leaves the queue
        self._send(now, peer, group, Hello(_NO_DIGEST))

    def _push(self, now: float, group: bytes, sender: bytes | None, envelopes: list[bytes]) -> None:
        """To all devices of the group except `sender`."""
        sessions = [(i, p.sessions.get(group)) for i, p in self._peers.items() if i != sender]
        targets = [i for i, s in sessions if s and s.active]
        for limit in {self._max_envelopes(peer) for peer in targets}:
            for part in _split_by_size(envelopes, limit):
                for peer in targets:
                    if self._max_envelopes(peer) == limit:
                        self._send(now, peer, group, PushRecords(part))

    def _max_envelopes(self, peer: bytes) -> int:
        return MAX_RELAYED_ENVELOPES if self.is_relayed(peer) else MAX_ENVELOPES

    def _send(self, now: float, peer: bytes, group: bytes, request: Request) -> None:
        state = self._peers.get(peer)
        if state is None:
            return
        if isinstance(request, PushRecords) and len(state.queue) >= MAX_QUEUED:
            # The peer is slow. It will fetch the record after a greeting.
            if session := state.sessions.get(group):
                session.next_hello = min(session.next_hello, now + HELLO_SOON)
            return
        state.queue.append((group, request))
        self._pump(now, peer)

    def _pump(self, now: float, peer: bytes) -> None:
        """Sends queued requests while there is room."""
        state = self._peers.get(peer)
        while state and state.in_flight < (
            MAX_IN_FLIGHT if state.accepted else MAX_EARLY_IN_FLIGHT
        ):
            # Until the peer accepted a greeting, everything else waits
            sendable = (
                i for i, (_, r) in enumerate(state.queue) if state.accepted or isinstance(r, Hello)
            )
            index = next(sendable, None)
            if index is None:
                return
            group, request = state.queue[index]
            del state.queue[index]
            if isinstance(request, Hello):
                greeting = self._greeting(group)
                if greeting is None:
                    continue
                request = greeting
            try:
                keys = self._store.info(group).keys
            except StoreError:
                continue
            data = keys.seal(self._local, peer, encode_message(request))
            if isinstance(request, PushRecords):
                request = PushRecords([])  # the content is no longer needed
            self._next_tag += 1
            self._pending[self._next_tag] = _Pending(
                peer, group, request, data[:24], now + REQUEST_LIMIT
            )
            state.in_flight += 1
            self._actions.append(SendRequest(peer, self._next_tag, data))

    # ------------------------------------------------------------------
    # Answering
    # ------------------------------------------------------------------

    def _answer(self, now: float, peer: bytes, group: bytes, request: Request) -> Response | None:
        match request:
            case Hello():
                return self._greeting(group) if self._greeted(now, peer, group, request) else None
            case GetSummary():
                with self._store.lock:
                    state = self._state(group)
                    return _summary(state, request.after) if state else None
            case GetRecords():
                with self._store.lock:
                    state = self._state(group)
                    if state is None:
                        return None
                    return Records(_requested(state, request, self._max_envelopes(peer)))
            case PushRecords():
                outcomes = self._merge(now, group, peer, request.envelopes)
                if outcomes is None:
                    return None
                new = sum(o.is_new for o in outcomes)
                known = sum(o in (Outcome.KNOWN, Outcome.STALE) for o in outcomes)
                return PushAck(new, known, len(outcomes) - new - known)
            case GetBlob():
                return NotFound() if self.is_relayed(peer) else self._read_file(group, request)

    def _greeted(self, now: float, peer: bytes, group: bytes, hello: Hello) -> bool:
        """A greeting, as request or response. False if the proof is wrong."""
        own = self._digest(group)
        state = self._peers.get(peer)
        session = self._session(peer, group)
        if state is None or session is None:
            return False
        if hello.member is not None and not verify_member_proof(
            hello.member, hello.sig or b"", group, peer
        ):
            logger.warning("Wrong proof of membership")
            was_active, session.active = session.active, False
            session.blocked = True
            session.current = None
            if was_active:
                self._actions.append(PeersChanged(group))
            return False
        state.greeted = True
        changed = not session.active or session.member != hello.member
        session.active, session.member = True, hello.member
        start = False
        if session.current:
            # Only a new digest counts, so two devices that never become equal
            # do not greet endlessly
            session.current.outdated |= session.current.digest != hello.digest
            session.current.digest = hello.digest
        elif own != hello.digest:
            session.current = _Pass(hello.digest)
            start = True
        if changed:
            self._actions.append(PeersChanged(group))
        if own == hello.digest:
            self._groups[group].last_sync = now_ms()
            self._actions.append(Synced(group, peer))
        if start:
            self._send(now, peer, group, GetSummary())
        return True

    # ------------------------------------------------------------------
    # Catching up
    # ------------------------------------------------------------------

    def _handle_response(
        self, now: float, peer: bytes, group: bytes, request: Request, response: Response | None
    ) -> None:
        session = self._session(peer, group)
        hello_again = False
        if isinstance(request, Hello) and session:
            session.hello_pending = False
            hello_again, session.hello_again = session.hello_again, False
        match response:
            case Hello():
                if session and not session.blocked and self._greeted(now, peer, group, response):
                    self._peers[peer].accepted = True
            case Summary():
                self._summary_arrived(now, peer, group, response)
            case Records():
                outcomes = self._merge(now, group, peer, response.envelopes)
                self._records_arrived(now, peer, group, outcomes)
            case None if isinstance(request, GetSummary | GetRecords) and session:
                session.current = None  # the next greeting starts again
        if isinstance(request, GetBlob):
            self._piece_arrived(now, peer, group, request, response)
        if hello_again:
            self._hello(now, peer, group)

    def _wants(self, group: bytes, claim: _Claim) -> bool:
        if (claim.key[0], claim.hash8) in self._groups[group].rejected:
            return False
        try:
            return self._store.wants(group, claim.key, claim.rev, claim.hash8)
        except StoreError:
            return False

    def _summary_arrived(self, now: float, peer: bytes, group: bytes, summary: Summary) -> None:
        session = self._session(peer, group)
        if session is None or session.current is None or group not in self._groups:
            return
        current = session.current
        claims = [
            _Claim((author, id_), rev, hash8)
            for author, entries in summary.authors
            for id_, rev, hash8 in entries
        ]
        current.entries += len(claims)
        keys = [c.key for c in claims]
        ascending = all(a < b for a, b in itertools.pairwise(keys)) and (
            not keys or current.after is None or keys[0] > current.after
        )
        if not ascending or current.entries > MAX_SUMMARY_ENTRIES or (summary.more and not claims):
            logger.warning("Impossible summary")
            session.current = None
            return
        current.after = keys[-1] if keys else current.after
        current.more = summary.more
        current.wanted = [c for c in claims if self._wants(group, c) and c not in session.failed]
        self._continue_pass(now, peer, group, session)

    def _records_arrived(
        self, now: float, peer: bytes, group: bytes, outcomes: list[Outcome] | None
    ) -> None:
        session = self._session(peer, group)
        if session is None or group not in self._groups:
            return
        current = session.current
        if current is None or outcomes is None:
            session.current = None
            return
        progress = any(o.is_new for o in outcomes)
        current.got_new |= progress
        before = len(current.wanted)
        current.wanted = [c for c in current.wanted if self._wants(group, c)]
        # The peer has more to say as long as each round brings something
        if not progress and len(current.wanted) == before:
            for claim in current.wanted:
                session.failed.add(claim)
            current.wanted = []
        self._continue_pass(now, peer, group, session)

    def _continue_pass(self, now: float, peer: bytes, group: bytes, session: _Session) -> None:
        """Missing records first, then the next page of the summary."""
        current = session.current
        assert current is not None
        if current.wanted:
            keys: dict[bytes, list[bytes]] = {}
            for claim in current.wanted:
                keys.setdefault(claim.key[0], []).append(claim.key[1])
            self._send(now, peer, group, GetRecords(list(keys.items())))
        elif current.more:
            self._send(now, peer, group, GetSummary(current.after))
        else:
            session.current = None
            # Shows whether both are equal now. Only after progress, so two
            # devices that never become equal do not greet endlessly.
            if current.got_new or current.outdated:
                self._hello(now, peer, group)

    def _merge(
        self, now: float, group: bytes, peer: bytes, envelopes: list[bytes]
    ) -> list[Outcome] | None:
        """Stores what arrived and passes on what was new."""
        known = self._groups.get(group)
        if known is None:
            return None
        try:
            results = self._store.receive(group, envelopes)
        except StoreError:
            return None
        except Exception:
            logger.exception("Cannot store records")
            return None
        new = []
        for envelope, (outcome, item) in zip(envelopes, results, strict=True):
            if outcome.is_new:
                new.append(envelope)
            if isinstance(item, ValidationError):
                logger.warning("Refused a record: %s", item)
                if item.is_signed and (version := version_of(envelope)):
                    known.rejected.add((version[0], version[1][:8]))
            elif outcome is Outcome.REPLACED_OWN:
                self._actions.append(OwnReplaced(group, item.key))
        if any(outcome is Outcome.GROUP_FULL for outcome, _ in results):
            self._actions.append(GroupFull(group))
        if new:
            known.digest = known.missing = None
            self._push(now, group, peer, new)
            self._actions.append(Changed(group))
        return [outcome for outcome, _ in results]

    # ------------------------------------------------------------------
    # Files
    # ------------------------------------------------------------------

    def _read_file(self, group: bytes, request: GetBlob) -> Response:
        """Only files that a record of this very group names are handed out."""
        with self._store.lock:
            state = self._state(group)
            allowed = state is not None and request.hash in state.attachments()
        if not allowed or self._files is None:
            return NotFound()
        found = self._files.read(request.hash, request.offset, MAX_BLOB_PIECE)
        return Blob(*found) if found else NotFound()

    def _missing_files(self, group: bytes) -> dict[bytes, Attachment]:
        known = self._groups[group]
        if known.missing is None:
            assert self._files is not None
            with self._store.lock:
                state = self._state(group)
                files = state.attachments() if state else {}
            known.missing = {h: a for h, a in files.items() if not self._files.has(h)}
        return known.missing

    def _start_downloads(self, now: float) -> None:
        if self._files is None:
            return
        for group in self._groups:
            for file_hash in self._missing_files(group):
                if len(self._downloads) >= MAX_DOWNLOADS:
                    return
                if file_hash in self._downloads:
                    continue
                for peer, state in self._peers.items():
                    session = state.sessions.get(group)
                    ready = session and session.active and state.accepted and not state.relayed
                    if ready and self._not_before.get((peer, file_hash), 0) <= now:
                        self._downloads[file_hash] = peer
                        self._next_piece(now, peer, group, file_hash)
                        break

    def _next_piece(self, now: float, peer: bytes, group: bytes, file_hash: bytes) -> None:
        assert self._files is not None
        self._send(now, peer, group, GetBlob(file_hash, self._files.received(file_hash)))

    def _piece_arrived(
        self, now: float, peer: bytes, group: bytes, request: GetBlob, response: Response | None
    ) -> None:
        assert self._files is not None
        file = self._missing_files(group).get(request.hash) if group in self._groups else None
        if file and isinstance(response, Blob) and response.total == file.size:
            try:
                self._files.append(file.hash, request.offset, response.data)
                if self._files.received(file.hash) < file.size:
                    if not self.is_relayed(peer):
                        self._next_piece(now, peer, group, file.hash)
                        return
                elif self._files.finish(file):
                    for known in self._groups.values():
                        known.missing = None  # another group may have named it, too
                    self._downloads.pop(file.hash, None)
                    self._actions.append(FileReceived(group, file.hash))
                    return
                else:
                    logger.warning("A received file was damaged")
            except OSError as e:
                logger.error("Cannot store a received file: %s", e)
        # Another peer may have it, or this one later
        self._downloads.pop(request.hash, None)
        self._not_before[peer, request.hash] = now + RETRY_FILE


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------


def _split_by_size(envelopes: Iterable[bytes], limit: int) -> list[list[bytes]]:
    """Parts of at most `limit` bytes; a larger envelope goes alone."""
    parts: list[list[bytes]] = []
    size = 0
    for envelope in envelopes:
        size += len(envelope)
        if not parts or size > limit:
            parts.append([])
            size = len(envelope)
        parts[-1].append(envelope)
    return parts


def _requested(state: GroupState, request: GetRecords, limit: int) -> list[bytes]:
    """As much as fits into one response; the peer asks again for the rest."""
    envelopes: list[bytes] = []
    size = 0
    for author, ids in request.keys:
        for id_ in ids:
            record = state.get((author, id_))
            if record is None:
                continue
            envelope = record.to_envelope()
            size += len(envelope)
            if size > limit and envelopes:
                return envelopes
            envelopes.append(envelope)
    return envelopes


def _uint_len(value: int) -> int:
    """Size of an unsigned integer in CBOR."""
    return (
        1
        if value < 24
        else 2
        if value < 1 << 8
        else 3
        if value < 1 << 16
        else (5 if value < 1 << 32 else 9)
    )


def _summary(state: GroupState, after: RecordKey | None) -> Summary:
    """One page of at most MAX_SUMMARY bytes."""
    # Upper limits of the encoded sizes: byte strings with their heads and the
    # arrays around them, without the revision
    entry_size, author_size, frame_size = 1 + 17 + 9, 1 + 34 + 5, 32
    authors: list[tuple[bytes, list[tuple[bytes, int, bytes]]]] = []
    size = frame_size
    for record in state.records_after(after):
        is_new_author = not authors or authors[-1][0] != record.author
        size += entry_size + _uint_len(record.rev) + author_size * is_new_author
        if size > MAX_SUMMARY:
            return Summary(authors, True)
        if is_new_author:
            authors.append((record.author, []))
        authors[-1][1].append((record.id, record.rev, record.payload_hash[:8]))
    return Summary(authors, False)
