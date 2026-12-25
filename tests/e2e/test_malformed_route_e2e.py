"""A malformed route closes only the connection that sent it."""
import base64
import json
import os
import struct
import time

import pytest
import websocket
from hivemind_bus_client.client import HiveMessageBusClient
from hivemind_bus_client.identity import NodeIdentity
from hivescope import TopologyBuilder
from json_database import JsonStorage

KEY, PASSWORD = "kitchen-key", "kitchen-password"


@pytest.fixture
def master():
    topology = TopologyBuilder()
    node = topology.add_master("M0", use_loopback=True)
    node.register_satellite(KEY, password=PASSWORD)
    topology.start_all()
    yield node
    topology.stop_all()


def test_a_hello_with_a_wrong_route_is_refused_and_the_next_client_is_served(
        master, tmp_path):
    auth = base64.b64encode(f"stranger:{KEY}".encode()).decode()
    sock = websocket.create_connection(
        f"{master.network_protocol.url}/?authorization={auth}", timeout=10)
    sock.send(json.dumps({"msg_type": "hello", "payload": {}, "route": "text"}))
    frame = sock.recv_frame()
    while frame.opcode != websocket.ABNF.OPCODE_CLOSE:
        frame = sock.recv_frame()
    assert struct.unpack("!H", frame.data[:2])[0] == 1008
    assert frame.data[2:] == b"malformed frame"
    assert [r["reason"] for r in
            master.hm_protocol.get_recent_rejections()] == ["malformed_frame"]

    host, port = master.network_protocol.url.rstrip("/").rsplit(":", 1)
    identity = NodeIdentity(
        identity_file=JsonStorage(os.path.join(tmp_path, "kitchen.json")))
    identity.name = "kitchen"
    client = HiveMessageBusClient(
        key=KEY, password=PASSWORD, host=host, port=int(port),
        useragent="kitchen", self_signed=False, identity=identity)
    client.connect(site_id="kitchen")
    client.wait_for_handshake(timeout=15)
    # the server counts the client when its last handshake message arrives
    deadline = time.monotonic() + 15
    while not master.hm_protocol.clients and time.monotonic() < deadline:
        time.sleep(0.05)
    assert len(master.hm_protocol.clients) == 1
    client.close()
