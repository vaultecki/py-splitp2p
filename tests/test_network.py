import gc
import json
import socket
import threading
import time
from unittest.mock import MagicMock, patch

import pytest
import trio

import crypto
import network
import storage
from models import Expense, Settlement, Split, User


class DummyCallbacks(network.NetworkCallbacks):
    pass


def make_network(**kw):
    group_key = crypto.generate_group_key()
    return network.P2PNetwork(group_key, "topic1", DummyCallbacks(), **kw), group_key


def test_init_sets_defaults():
    net, _ = make_network()
    assert net.topic_id == "splitp2p-topic1"
    assert net._host is None
    assert net._pubsub is None
    assert net._running is False
    assert net._peers == set()


def test_set_db():
    net, _ = make_network()
    fake_db = object()
    net.set_db(fake_db, "g1")
    assert net._db is fake_db
    assert net._group_id == "g1"


def test_stop_queues_stop_command():
    net, _ = make_network()
    net._running = True
    net.stop()
    assert net._running is False
    assert net._cmd_queue.get_nowait() == {"cmd": "stop"}


def test_publish_raw_queues_only_when_running():
    net, _ = make_network()
    net._publish_raw(b"data")
    assert net._cmd_queue.empty()

    net._running = True
    net._publish_raw(b"data")
    cmd = net._cmd_queue.get_nowait()
    assert cmd == {"cmd": "publish", "data": b"data"}


def test_make_packet_roundtrips_through_encrypt_record():
    net, group_key = make_network()
    exp = Expense.create(group_id="g1", description="Dinner", amount=1000, author_pubkey="alice")
    raw = net._make_packet("expense", exp, belongs_to="x")
    pkt = json.loads(raw)
    assert pkt["type"] == "expense"
    assert pkt["id"] == exp.id
    assert pkt["belongs_to"] == "x"

    decrypted = crypto.decrypt_record(bytes.fromhex(pkt["data"]), group_key, Expense)
    assert decrypted is not None
    assert decrypted.description == "Dinner"


def test_publish_expense_queues_packet_when_running():
    net, group_key = make_network()
    net._running = True
    exp = Expense.create(group_id="g1", description="Taxi", amount=500, author_pubkey="alice")
    net.publish_expense(exp)
    cmd = net._cmd_queue.get_nowait()
    pkt = json.loads(cmd["data"])
    assert pkt["type"] == "expense"
    decrypted = crypto.decrypt_record(bytes.fromhex(pkt["data"]), group_key, Expense)
    assert decrypted is not None
    assert decrypted.description == "Taxi"


def _row_for(ptype: str) -> dict:
    base = {
        "id": "rec1",
        "timestamp": 100,
        "lamport_clock": 1,
        "author_pubkey": "alice",
        "signature": "",
    }
    if ptype == "expense":
        base.update(
            group_id="g1",
            expense_date=100,
            is_deleted=0,
            amount=1000,
            description="Dinner",
            category=None,
            original_amount=None,
            original_currency=None,
        )
    elif ptype == "settlement":
        base.update(group_id="g1", is_deleted=0, from_key="bob", to_key="alice", amount=500)
    elif ptype == "split":
        base.update(belongs_to="e1", payer_key="alice", debtor_key="bob", amount=500)
    return base


@pytest.mark.parametrize(
    "ptype, model_cls", [("expense", Expense), ("settlement", Settlement), ("split", Split)]
)
def test_row_to_wire_roundtrips_for_each_type(ptype, model_cls):
    net, group_key = make_network()
    row = _row_for(ptype)
    blob = net._row_to_wire(row, ptype)
    assert blob is not None
    restored = crypto.decrypt_record(blob, group_key, model_cls)
    assert restored is not None
    assert restored.id == "rec1"


def test_row_to_wire_returns_none_for_unknown_type():
    net, _ = make_network()
    assert net._row_to_wire({"id": "x"}, "bogus") is None


def test_row_to_wire_strips_is_stored_for_attachments():
    net, group_key = make_network()
    from models import Attachment

    row = {
        "id": "a1",
        "belongs_to": "e1",
        "timestamp": 1,
        "lamport_clock": 1,
        "author_pubkey": "alice",
        "sha256": "deadbeef",
        "filename": "r.png",
        "mime": "image/png",
        "size": 10,
        "signature": "",
        "is_stored": 1,
    }
    blob = net._row_to_wire(row, "attachment")
    assert blob is not None
    restored = crypto.decrypt_record(blob, group_key, Attachment)
    assert restored is not None
    assert restored.sha256 == "deadbeef"


def test_build_listen_addrs_returns_nonempty_list():
    addrs = network._build_listen_addrs(9999)
    assert len(addrs) >= 1


def test_create_node_uses_correct_gossipsub_params():
    """Regression test: GossipSub() must be called with explicit degree params,
    matching this libp2p version's required signature (see network.py fix)."""
    net, _ = make_network()

    fake_host = MagicMock()
    fake_gossipsub = MagicMock()
    fake_pubsub = MagicMock()

    with (
        patch("libp2p.new_host", return_value=fake_host) as mock_new_host,
        patch("libp2p.pubsub.gossipsub.GossipSub", return_value=fake_gossipsub) as mock_gossipsub,
        patch("libp2p.pubsub.pubsub.Pubsub", return_value=fake_pubsub),
    ):
        listen_addrs = net._create_node()

    assert net._host is fake_host
    assert net._pubsub is fake_pubsub
    assert isinstance(listen_addrs, list) and listen_addrs
    mock_new_host.assert_called_once()
    _, gs_kwargs = mock_gossipsub.call_args
    assert gs_kwargs["degree"] == 6
    assert gs_kwargs["degree_low"] == 4
    assert gs_kwargs["degree_high"] == 12
    assert gs_kwargs["protocols"]
    assert gs_kwargs["heartbeat_interval"] == 1
    fake_host.set_stream_handler.assert_any_call(network.FILE_PROTOCOL, net._file_serve_handler)
    fake_host.set_stream_handler.assert_any_call(
        network.HISTORY_PROTOCOL, net._history_serve_handler
    )


def test_finish_start_node_calls_subscribe_and_status_callback():
    net, _ = make_network()
    net._host = MagicMock()
    net._host.get_id.return_value.to_string.return_value = "peer123"
    net._host.get_addrs.return_value = []

    async def fake_subscribe(topic_id):
        return MagicMock()

    net._pubsub = MagicMock()
    net._pubsub.subscribe = fake_subscribe
    net.callbacks = MagicMock()

    trio.run(net._finish_start_node)

    assert net._running is True
    net.callbacks.on_status_changed.assert_called_once_with(True, "peer123")
    assert net._sub is not None


def _signed_user(name: str, group_id: str = "g1") -> User:
    key = crypto.generate_private_key()
    user = User.create(crypto.get_public_key_hex(key), name, group_id)
    user.signature = crypto.sign_record(user, key)
    return user


def test_user_announce_publishes_the_signed_record():
    net, _ = make_network(group_id="g1")
    sent = []

    async def fake_publish(topic_id, data):
        sent.append(data)

    net._pubsub = MagicMock()
    net._pubsub.publish = fake_publish
    trio.run(net._publish_user_announce)  # no identity yet: nothing to announce
    assert sent == []

    net.set_own_user(_signed_user("Alice"))
    trio.run(net._publish_user_announce)
    net.callbacks = MagicMock()
    trio.run(net._dispatch, MagicMock(data=sent[0]))
    assert net.callbacks.on_user_received.call_args[0][0].name == "Alice"


def test_pick_port_skips_a_port_in_use():
    with socket.socket() as busy:
        busy.bind(("0.0.0.0", 0))
        busy.listen()
        port = busy.getsockname()[1]
        assert network.pick_port(port) != port
    assert network.pick_port(port) == port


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


# ---------------------------------------------------------------------------
# Real nodes on the loopback interface (no mDNS, nothing leaves the machine)
# ---------------------------------------------------------------------------


class RecordingCallbacks(network.NetworkCallbacks):
    def __init__(self):
        self.online = threading.Event()
        self.offline = threading.Event()
        self.connect_results = []
        self.users = []
        self.history = []

    def on_history_synced(self, counts):
        self.history.append("ok")

    def on_history_failed(self, peer_id):
        self.history.append("failed")

    def on_status_changed(self, online, peer_id):
        (self.online if online else self.offline).set()

    def on_connect_result(self, address, error):
        self.connect_results.append(error)

    def on_user_received(self, user):
        self.users.append(user.name)


def _wait_for(condition, timeout=15):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def start_node(monkeypatch, tmp_path):
    import multiaddr

    async def no_lan(self):
        pass

    monkeypatch.setattr(network.P2PNetwork, "_lan_discovery", no_lan)
    monkeypatch.setattr(
        network,
        "_build_listen_addrs",
        lambda port: [multiaddr.Multiaddr(f"/ip4/127.0.0.1/tcp/{port}")],
    )
    monkeypatch.setattr(storage, "STORAGE_DIR", str(tmp_path))
    gc.collect()  # Tk objects of other tests must not be freed in a node's thread
    nodes = []

    def start(topic="topic1", name="Alice"):
        cb = RecordingCallbacks()
        db = storage.init_db(":memory:")
        net = network.P2PNetwork(b"k" * 32, topic, cb, db=db, group_id="g1")
        net.set_own_user(_signed_user(name))
        nodes.append((net, cb))
        net.start_in_thread()
        assert cb.online.wait(15)
        return net, cb

    yield start
    for net, _ in nodes:
        net.stop()
    for _, cb in nodes:
        assert cb.offline.wait(15), "node did not stop"


def test_connect_by_ip_and_port_only(start_node):
    """Also: a second instance on the same machine gets its own port, and
    nodes of other groups don't count as group peers."""
    a, a_cb = start_node()
    b, b_cb = start_node(name="Bob")
    other, other_cb = start_node(topic="another-group")
    assert len({a.port, b.port, other.port}) == 3

    b.connect_to_peer(f"127.0.0.1:{a.port}")
    other.connect_to_peer(f"127.0.0.1:{a.port}")
    assert _wait_for(lambda: b_cb.connect_results and other_cb.connect_results)
    assert b_cb.connect_results == other_cb.connect_results == [""]
    assert _wait_for(lambda: a.peer_count and b.peer_count)
    assert a.known_peers() == [b.peer_id]
    assert b.known_peers() == [a.peer_id]
    assert other.peer_count == 0

    # Live updates start within seconds, not at the library's 120 s heartbeat
    def in_mesh(node, peer):
        return any(str(p) == peer.peer_id for p in node._router.mesh.get(node.topic_id, ()))

    assert _wait_for(lambda: in_mesh(a, b) and in_mesh(b, a), timeout=5)

    # A new display name reaches connected peers right away
    b.publish_member(_signed_user("Robert"))
    assert _wait_for(lambda: "Robert" in a_cb.users)

    # Every history request gets an answer, also from a peer that has none for us
    assert _wait_for(lambda: a_cb.history == b_cb.history == ["ok"])
    b._cmd_queue.put({"cmd": "req_history_from", "peer_id": other.peer_id})
    assert _wait_for(lambda: b_cb.history == ["ok", "failed"])

    b.connect_to_peer(f"127.0.0.1:{b.port}")
    b.connect_to_peer(f"127.0.0.1:{network.pick_port(20000)}")
    assert _wait_for(lambda: len(b_cb.connect_results) == 3, timeout=20)
    assert all(b_cb.connect_results[1:])
