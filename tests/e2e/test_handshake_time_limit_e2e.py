"""A connection that does not complete its handshake is closed at a limit."""
import base64
import json
import os
import struct
import threading
import time
from unittest.mock import MagicMock, patch

import pytest
import websocket
from hivemind_bus_client.client import HiveMessageBusClient
from hivemind_bus_client.identity import NodeIdentity
from hivemind_core.config import _DEFAULT
from hivemind_core.protocol import HiveMindListenerProtocol
from hivescope import TopologyBuilder
from json_database import JsonStorage

KEY, PASSWORD = "kitchen-key", "kitchen-password"
LIMIT = 1.0


def _wait_for(condition, timeout: float = 20.0) -> bool:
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
    node.register_satellite(KEY, password=PASSWORD)
    node.hm_protocol.handshake_timeout = LIMIT
    topology.start_all()
    yield node
    topology.stop_all()


@pytest.fixture
def client(master, tmp_path):
    host, port = master.network_protocol.url.rstrip("/").rsplit(":", 1)
    identity = NodeIdentity(
        identity_file=JsonStorage(os.path.join(tmp_path, "kitchen.json")))
    identity.name = "kitchen"
    client = HiveMessageBusClient(
        key=KEY, password=PASSWORD, host=host, port=int(port),
        useragent="kitchen", self_signed=False, identity=identity)
    yield client
    client.close()


def _stranger(master):
    auth = base64.b64encode(f"stranger:{KEY}".encode()).decode()
    return websocket.create_connection(
        f"{master.network_protocol.url}/?authorization={auth}", timeout=10)


def _close_frame(sock):
    """Read to the close frame, and return its code and its reason."""
    while True:
        frame = sock.recv_frame()
        if frame.opcode == websocket.ABNF.OPCODE_CLOSE:
            return struct.unpack("!H", frame.data[:2])[0], frame.data[2:].decode()


def _limit_threads():
    return {t for t in threading.enumerate() if t.name == "hivemind-handshake-limit"}


def test_silent_connections_are_closed_at_the_limit(master):
    of_other_tests = _limit_threads()  # servers with the default limit
    start = time.monotonic()
    socks = [_stranger(master) for _ in range(5)]
    assert len(_limit_threads() - of_other_tests) == 1  # one for all of them
    socks[0].send(json.dumps({"msg_type": "hello", "payload": {}}))

    assert [_close_frame(s) for s in socks] == [
        (1013, "handshake not complete in time")] * 5
    assert LIMIT <= time.monotonic() - start < 5 * LIMIT
    assert _wait_for(lambda: master.network_protocol._clients == [])
    assert [r["reason"] for r in
            master.hm_protocol.get_recent_rejections()] == ["handshake_timeout"] * 5
    assert _wait_for(lambda: _limit_threads() <= of_other_tests)


def test_a_client_stays_after_the_limit(master, client):
    closes = []
    client.connect(site_id="kitchen")
    client.wait_for_handshake(timeout=15)
    client.emitter.on("close", lambda *_: closes.append(1))

    assert not _wait_for(lambda: closes, 2 * LIMIT)
    assert len(master.hm_protocol.clients) == 1


def test_a_handshake_that_starts_too_late_is_not_a_failed_one(master):
    """A slow device sends its first Noise message while the server closes the
    connection. The server checked no password, so it counts no failure."""
    protocol = master.hm_protocol
    protocol.noise_psk(PASSWORD)  # nothing delays the server's answer
    sock = _stranger(master)
    assert _wait_for(protocol.get_recent_rejections)

    sock.send(json.dumps({"msg_type": "shake", "payload": {"noise": {
        "pattern": "XXpsk2", "suite": "25519_ChaChaPoly_SHA256",
        "msg": "00" * 48}}}))

    assert _wait_for(lambda: [r for r in master.recorder.snapshot()
                              if r.direction == "in"])
    assert _close_frame(sock) == (1013, "handshake not complete in time")
    sock.close()
    assert _wait_for(lambda: master.network_protocol._clients == [])
    assert KEY not in protocol._key_failures._failures
    assert [r["reason"] for r in
            protocol.get_recent_rejections()] == ["handshake_timeout"]


@pytest.mark.parametrize("config, limit", [
    ({}, 120), ({"handshake_timeout": 300}, 300), ({"handshake_timeout": 0}, 0)])
def test_the_limit_comes_from_the_server_config(config, limit):
    assert _DEFAULT["handshake_timeout"] == 120
    with patch("hivemind_core.protocol.get_server_config", return_value=config):
        protocol = HiveMindListenerProtocol(agent_protocol=MagicMock(), db=MagicMock())
    assert protocol.handshake_timeout == limit


@pytest.mark.parametrize("value", [-5, "two minutes", None, float("nan")])
def test_a_value_that_is_no_limit_is_reported(value):
    with patch("hivemind_core.protocol.get_server_config",
               return_value={"handshake_timeout": value}), \
            patch("hivemind_core.protocol.LOG.warning") as warning:
        protocol = HiveMindListenerProtocol(agent_protocol=MagicMock(), db=MagicMock())

    assert protocol.handshake_timeout == 120
    texts = [c.args[0] for c in warning.call_args_list
             if "handshake_timeout" in c.args[0]]
    assert len(texts) == 1
    assert repr(value) in texts[0] and "using 120 seconds" in texts[0]


def test_zero_sets_no_limit(master):
    protocol = master.hm_protocol
    protocol.handshake_timeout = 0
    sock = _stranger(master)
    assert _wait_for(lambda: master.network_protocol._clients)

    time.sleep(2 * LIMIT)

    assert len(master.network_protocol._clients) == 1
    assert protocol.get_recent_rejections() == []
    sock.close()
