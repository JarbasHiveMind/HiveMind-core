"""A database fault is not a revoke.

A real client is connected over a real websocket while the database cannot be
read. The plugins report that in two ways: as no row, or with an exception.
"""
import sqlite3
import time
from unittest.mock import Mock, patch

import pytest
from hivemind_bus_client.client import HiveMessageBusClient
from hivemind_bus_client.identity import NodeIdentity
from hivemind_core.database import ClientDatabase
from hivescope.topology import TopologyBuilder
from json_database import JsonStorage
from ovos_bus_client.message import Message

SQLITE = "hivemind-sqlite-db-plugin"
JSON = "hivemind-json-db-plugin"
UTTERANCE = "recognizer_loop:utterance"
KEY = "kitchen-key"
PASSWORD = "kitchen-password"


def _wait_for(condition, timeout: float = 15.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


def _open(module):
    return ClientDatabase({"module": module, module: {"name": "fault-test"}})


class Home:
    """One master, and one client that is connected to it."""

    def __init__(self, module, tmp_path):
        self.module = module
        with _open(module) as db:
            db.add_client("kitchen", KEY, password=PASSWORD,
                          allowed_types=[UTTERANCE])
        self.topology = TopologyBuilder()
        self.master = self.topology.add_master(
            "M0", use_loopback=True, db=_open(module))
        self.protocol = self.master.hm_protocol
        self.protocol.last_seen_update_interval = 0
        self.heard = []
        self.master.agent_protocol.bus.on(
            UTTERANCE, lambda m: self.heard.append(m.data["utterances"][0]))
        self.topology.start_all()

        host, port = self.master.network_protocol.url.rstrip("/").rsplit(":", 1)
        identity = NodeIdentity(
            identity_file=JsonStorage(str(tmp_path / "kitchen.json")))
        identity.name = "kitchen"
        self.closes = []
        self.client = HiveMessageBusClient(
            key=KEY, password=PASSWORD, host=host, port=int(port),
            useragent="kitchen", self_signed=False, identity=identity)
        self.client.connect(site_id="kitchen")
        self.client.wait_for_handshake(timeout=15)
        self.client.emitter.on("close", lambda *_: self.closes.append(1))
        assert _wait_for(lambda: self.protocol.clients)
        self.connection, = self.protocol.clients.values()
        # The server can still read the row for the HELLO here. That read would
        # put the row back in the cache after a test drops it.
        self.say("ready")
        assert _wait_for(lambda: self.heard == ["ready"]), self.heard
        assert self.keepalive()  # the loop is done with the message
        self.heard.clear()

    def say(self, text):
        self.client.emit(Message(UTTERANCE, {"utterances": [text]}))

    def keepalive(self):
        """What the websocket transport calls on a pong, on its loop."""
        done = []

        def pong():
            self.protocol.update_last_seen(self.connection)
            done.append(1)

        self.master.network_protocol._loop.call_soon_threadsafe(pong)
        return _wait_for(lambda: done, 5)

    def read_fault(self, fault):
        """Every read of the server fails, in the way of ``fault``."""
        behaviour = ({"return_value": None} if fault == "no row" else
                     {"side_effect": sqlite3.OperationalError("disk I/O error")})
        return patch.multiple(
            self.protocol.db.db,
            **{name: Mock(**behaviour)
               for name in ("get_client_by_api_key", "get_client_by_id",
                            "search_by_value", "refresh")})

    def stop(self):
        self.client.close()
        self.topology.stop_all()


@pytest.fixture
def home(tmp_path):
    made = []

    def make(module=SQLITE):
        made.append(Home(module, tmp_path))
        return made[-1]

    yield make
    for h in made:
        h.stop()


faults = pytest.mark.parametrize("fault", ["no row", "raises"])


@faults
def test_a_client_stays_connected_over_a_read_fault(home, fault):
    h = home()
    with h.read_fault(fault):
        h.connection.invalidate_user()  # the cached row is over its 5 seconds
        h.say("during the fault")
        assert h.keepalive()
        assert not _wait_for(lambda: h.closes, 1)

    h.say("after the fault")

    assert _wait_for(lambda: "after the fault" in h.heard), h.heard
    assert "during the fault" not in h.heard  # unread rights admit nothing
    assert h.closes == []
    assert h.protocol.clients == {h.connection.peer: h.connection}


@faults
@pytest.mark.parametrize("module", [SQLITE, JSON])
@pytest.mark.parametrize("sign", ["message", "keepalive"])
def test_a_revoke_after_a_read_fault_closes_the_client(home, fault, module, sign):
    h = home(module)
    with h.read_fault(fault):
        h.connection.invalidate_user()
        h.say("during the fault")
        assert h.keepalive()
    with _open(module) as db:
        assert db.delete_client(KEY)
    if module == JSON:
        h.protocol.db.sync()  # this backend holds its file in memory
    h.connection.invalidate_user()

    if sign == "message":
        h.say("after the revoke")
    else:
        h.keepalive()

    assert _wait_for(lambda: h.closes)
    assert _wait_for(lambda: not h.protocol.clients)
    assert "after the revoke" not in h.heard
    # the client comes back once, and is told that its key is refused
    assert _wait_for(lambda: h.client._auth_rejected == "invalid api key")
    assert _open(module).get_client_by_id(1).api_key == "revoked"
