"""The plugins and the agent bus hear of a client when its handshake is
complete. A connection that knows only the access key is not reported, not at
its end either."""
import base64
import json
import os
import time

import pytest
import websocket
from hivemind_bus_client.client import HiveMessageBusClient
from hivemind_bus_client.identity import NodeIdentity
from hivescope import TopologyBuilder
from json_database import JsonStorage
from ovos_bus_client.message import Message

KEY, PASSWORD = "kitchen-key", "kitchen-password"
UTTERANCE = "recognizer_loop:utterance"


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
    node.register_satellite(KEY, password=PASSWORD, allowed_types=[UTTERANCE])
    node.hm_protocol.last_seen_update_interval = 0
    topology.start_all()
    yield node
    topology.stop_all()


@pytest.fixture
def reports(master):
    """What an agent plugin, a binary plugin, the owner of the listener and
    the agent bus hear, in order."""
    heard = []
    protocol = master.hm_protocol
    for name, callbacks in (("owner", protocol.callbacks),
                            ("binary", protocol.binary_data_protocol.callbacks),
                            ("agent", protocol.agent_protocol.callbacks)):
        for event in ("on_connect", "on_disconnect"):
            setattr(callbacks, event,
                    lambda c, who=f"{name} {event}": heard.append(who))
    for event in ("hive.client.connect", "hive.client.disconnect", UTTERANCE):
        protocol.agent_protocol.bus.on(event, lambda m: heard.append(m.msg_type))
    return heard


def _last_seen(master):
    return master.hm_protocol.db.get_client_by_api_key(KEY).last_seen


def test_an_access_key_alone_is_not_reported(master, reports):
    before = _last_seen(master)
    network = master.network_protocol
    auth = base64.b64encode(f"stranger:{KEY}".encode()).decode()
    sock = websocket.create_connection(
        f"{network.url}/?authorization={auth}", timeout=10)
    assert [json.loads(sock.recv())["msg_type"] for _ in range(2)] == [
        "hello", "shake"]
    sock.send(json.dumps({"msg_type": "hello", "payload": {}}))
    assert _wait_for(lambda: [r for r in master.recorder.snapshot()
                              if r.direction == "in"])
    connection, = network._clients
    # what the websocket transport calls on a pong
    network._loop.call_soon_threadsafe(
        master.hm_protocol.update_last_seen, connection)
    sock.close()

    assert _wait_for(lambda: connection.disconnected)
    done = []  # the loop is done with the disconnect
    network._loop.call_soon_threadsafe(done.append, 1)
    assert _wait_for(lambda: done)
    assert reports == []
    assert _last_seen(master) == before


def test_a_client_is_reported_once_and_before_its_first_message(
        master, reports, tmp_path):
    before = _last_seen(master)
    host, port = master.network_protocol.url.rstrip("/").rsplit(":", 1)
    identity = NodeIdentity(
        identity_file=JsonStorage(os.path.join(tmp_path, "kitchen.json")))
    identity.name = "kitchen"
    client = HiveMessageBusClient(
        key=KEY, password=PASSWORD, host=host, port=int(port),
        useragent="kitchen", self_signed=False, identity=identity)
    client.connect(site_id="kitchen")
    client.wait_for_handshake(timeout=15)
    client.emit(Message(UTTERANCE, {"utterances": ["hi"]}))
    assert _wait_for(lambda: UTTERANCE in reports)
    client.close()

    assert _wait_for(lambda: "hive.client.disconnect" in reports)
    assert reports == [
        "owner on_connect", "binary on_connect", "agent on_connect",
        "hive.client.connect", UTTERANCE,
        "owner on_disconnect", "binary on_disconnect", "agent on_disconnect",
        "hive.client.disconnect"]
    assert _last_seen(master) > max(before, 0)
