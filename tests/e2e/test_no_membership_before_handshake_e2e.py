"""An access key identifies a client and proves nothing (HIVEMIND-CRYPTO-1 §3.6).

A connection that did not complete the Noise handshake is not a member of the
mesh. It receives the HELLO and the HANDSHAKE that open the handshake, and
nothing else. The tests read the frames from a raw websocket.
"""
import base64
import json
import os
import time

import pytest
import websocket
from hivemind_bus_client.client import HiveMessageBusClient
from hivemind_bus_client.identity import NodeIdentity
from hivemind_bus_client.message import HiveMessage, HiveMessageType
from hivescope import TopologyBuilder
from json_database import JsonStorage
from ovos_bus_client.message import Message

HANDSHAKE_ONLY = ["hello", "shake"]


def _wait_for(condition, timeout: float = 15.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def master():
    topology = TopologyBuilder()
    node = topology.add_master("M0", use_loopback=True)
    node.register_satellite("kitchen-key", password="kitchen-pwd",
                            allowed_types=["recognizer_loop:utterance"])
    node.register_satellite("admin-key", password="admin-pwd", is_admin=True,
                            allowed_types=["speak"])
    topology.start_all()
    yield node
    topology.stop_all()


@pytest.fixture
def member(master, tmp_path):
    """Factory of clients that connect with a password."""
    clients = []

    def connect(name, on_open=None):
        host, port = master.network_protocol.url.rstrip("/").rsplit(":", 1)
        identity = NodeIdentity(identity_file=JsonStorage(
            os.path.join(tmp_path, f"{name}.json")))
        identity.name = name
        client = HiveMessageBusClient(
            key=f"{name}-key", password=f"{name}-pwd", host=host,
            port=int(port), useragent=name, self_signed=False,
            identity=identity)
        clients.append(client)
        if on_open is not None:
            on_open(client)
        client.connect(site_id=f"{name}-site")
        client.wait_for_handshake(timeout=15)
        return client

    yield connect
    for client in clients:
        client.close()


@pytest.fixture
def stranger(master):
    """A raw websocket that knows the access key and not the password. It sent
    a HELLO in the clear that names a session and a public key."""
    auth = base64.b64encode(b"stranger:kitchen-key").decode()
    sock = websocket.create_connection(
        f"{master.network_protocol.url}/?authorization={auth}", timeout=10)
    sock.send(json.dumps({"msg_type": "hello", "payload": {
        "session": {"session_id": "kitchen"}, "site_id": "kitchen-site",
        "pubkey": "a key of the stranger"}}))
    assert _wait_for(lambda: _inbound(master, "hello"))
    yield sock
    sock.close()


def _inbound(master, msg_type):
    return [r for r in master.recorder.snapshot()
            if r.direction == "in" and r.msg_type == msg_type]


def _server_side(master):
    """The connection object that the transport holds for the stranger."""
    connection, = [c for c in master.network_protocol._clients
                   if c.name == "stranger"]
    return connection


def _received(master, sock):
    """The type of each frame that the server sent before an end marker. The
    marker is a HANDSHAKE, which may always leave, and the server's loop sends
    it after the work that the loop already has. It uses the same queue as
    each other frame, so it cannot overtake one; a websocket pong can."""
    master.network_protocol._loop.call_soon_threadsafe(
        _server_side(master).send,
        HiveMessage(HiveMessageType.HANDSHAKE, {"end": True}))
    types = []
    while True:
        frame = json.loads(sock.recv())
        if frame["payload"].get("end"):
            return types
        types.append(frame["msg_type"])


def _speak(text, **context):
    return HiveMessage(HiveMessageType.BUS,
                       Message("speak", {"utterance": text}, context))


def test_a_broadcast_reaches_members_only(master, member, stranger):
    heard = []
    member("kitchen").on(HiveMessageType.BROADCAST,
                         lambda m: heard.append(m.payload.payload.data))

    member("admin").emit(HiveMessage(HiveMessageType.BROADCAST,
                                     _speak("private")))

    assert _wait_for(lambda: heard)
    assert heard == [{"utterance": "private"}]
    assert _received(master, stranger) == HANDSHAKE_ONLY


def test_a_propagate_and_a_ping_reach_members_only(master, member, stranger):
    heard = []
    member("kitchen").on(HiveMessageType.PROPAGATE,
                         lambda m: heard.append(m.payload.msg_type))
    sender = member("admin")

    sender.emit(HiveMessage(HiveMessageType.PROPAGATE, _speak("private")))
    sender.emit(HiveMessage(HiveMessageType.PROPAGATE, HiveMessage(
        HiveMessageType.PING, {"flood_id": "f1", "peer": "admin"})))

    assert _wait_for(lambda: {"bus", "ping"} <= set(heard)), heard
    assert _received(master, stranger) == HANDSHAKE_ONLY


def test_a_hello_in_the_clear_registers_nothing(master, stranger):
    connection = _server_side(master)

    assert master.hm_protocol.clients == {}
    assert connection.sess.session_id != "kitchen"
    assert connection.pub_key is None
    assert master.hm_protocol.trusted_pubkeys == {}


def test_a_direct_send_waits_for_the_handshake(master, stranger):
    """An agent or a binary plugin can hold the connection from
    ``on_connect`` and call ``send`` on it, before any HELLO."""
    connection = _server_side(master)

    connection.send(_speak("private"))

    assert _received(master, stranger) == HANDSHAKE_ONLY


def test_a_satellite_that_says_hello_first_still_connects(master, member):
    """An MQTT satellite opens its connection with a HELLO in the clear."""
    def hello_first(client):
        # on the socket, because ``emit`` refuses a message before the handshake
        client.once(HiveMessageType.HELLO, lambda _: client.client.send(
            json.dumps({"msg_type": "hello", "payload": {}})))

    client = member("kitchen", on_open=hello_first)

    assert _wait_for(lambda: len(_inbound(master, "hello")) == 2)
    assert _wait_for(lambda: master.connected_peers())
    peer, = master.connected_peers()
    heard = []
    client.on_mycroft("speak", heard.append)
    master.send_to_satellite(peer, _speak("answer"))
    assert _wait_for(lambda: heard)
    assert heard[0].data["utterance"] == "answer"
