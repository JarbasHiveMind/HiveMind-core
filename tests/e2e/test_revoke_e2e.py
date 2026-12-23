"""A revoke is final, and it takes effect without a reconnect.

The plugin contract keeps the row of a revoked client and sets its access key
to ``revoked``; the other fields go back to defaults, which grant PROPAGATE,
ESCALATE and BROADCAST. The tests use the released database plugins, and the
revoke goes through a second ``ClientDatabase``, as ``delete-client`` does in
its own process.
"""
import copy

import pytest
from hivemind_bus_client.message import HiveMessage, HiveMessageType
from hivemind_core.database import ClientDatabase
from hivemind_core.protocol import (POLICY_KICK_CLOSE_CODE,
                                    HiveMindListenerProtocol)
from hivescope.topology import TopologyBuilder
from ovos_bus_client.message import Message

SQLITE = "hivemind-sqlite-db-plugin"
JSON = "hivemind-json-db-plugin"
UTTERANCE = "recognizer_loop:utterance"


class Database(ClientDatabase):
    def __init__(self, module):
        super().__init__({"module": module, module: {"name": "revoke-test"}})

    def add_client(self, *args, can_escalate=True, can_propagate=True,
                   can_broadcast=True, **kwargs):
        """The hivescope signature; every grant is on in these tests."""
        with self:  # stored now, for the instance that revokes it
            return super().add_client(*args, **kwargs)


def _revoke(module, key):
    with Database(module) as db:
        assert db.delete_client(key)


def _row(module):
    """The first client, read from storage by a new instance."""
    return Database(module).get_client_by_id(1)


class Mesh:
    def __init__(self, module):
        self.module = module
        self.topology = TopologyBuilder()
        self.master = self.topology.add_master("M0", db=Database(module))
        # an admin, so that the grant of BROADCAST is checked as well
        self.sender = self.topology.add_satellite(
            "S0", upstream=self.master, is_admin=True, allowed_types=[UTTERANCE])
        self.other = self.topology.add_satellite(
            "S1", upstream=self.master, allowed_types=[UTTERANCE])
        self.closed = []

    def start(self):
        self.topology.start_all()
        connection = self.connection = self.sender._connection
        connection.disconnect = \
            lambda code=1000, reason="": self.closed.append((code, reason))
        return self

    def expire_row(self):
        """The 5 seconds that a connection may use its cached row are over."""
        self.connection._resolved_user_ts = 0.0

    def received(self, msg_type):
        return [r for r in self.other.recorder.snapshot()
                if r.direction == "in" and r.msg_type == msg_type.value]


@pytest.fixture
def mesh():
    made = []

    def make(module=SQLITE):
        made.append(Mesh(module))
        return made[-1]

    yield make
    for m in made:
        m.topology.stop_all()


def _wrapped(msg_type):
    return HiveMessage(msg_type, HiveMessage(
        HiveMessageType.BUS, Message("speak", {"utterance": "after the revoke"})))


@pytest.mark.parametrize("msg_type", [
    HiveMessageType.PROPAGATE, HiveMessageType.BROADCAST,
    HiveMessageType.CASCADE])
def test_a_revoked_client_reaches_no_peer_and_is_closed(mesh, msg_type):
    m = mesh().start()
    m.sender.send(_wrapped(msg_type))
    before = len(m.received(msg_type))
    assert before == 1  # the grant works until the revoke

    _revoke(SQLITE, m.connection.key)
    m.expire_row()
    m.sender.send(_wrapped(msg_type))

    assert len(m.received(msg_type)) == before
    assert m.closed == [(1008, "invalid api key")]


def test_a_revoked_client_does_not_escalate(mesh):
    m = mesh().start()
    escalated = []
    m.master.hm_protocol.escalate_callback = escalated.append
    m.sender.send(_wrapped(HiveMessageType.ESCALATE))
    assert len(escalated) == 1

    _revoke(SQLITE, m.connection.key)
    m.expire_row()
    m.sender.send(_wrapped(HiveMessageType.ESCALATE))

    assert len(escalated) == 1
    assert m.closed == [(1008, "invalid api key")]


def test_an_idle_revoked_client_is_closed_at_its_keepalive(mesh):
    m = mesh().start()
    m.master.hm_protocol.last_seen_update_interval = 0
    _revoke(SQLITE, m.connection.key)

    m.master.hm_protocol.update_last_seen(m.connection)

    assert m.closed == [(1008, "invalid api key")]
    assert _row(SQLITE).api_key == "revoked"


WRITES = ["psk", "noise pin", "intercom pin", "last seen"]


def _write(m, write):
    """One of the writes of the server to the row of a client."""
    protocol, connection = m.master.hm_protocol, m.connection
    if write == "psk":
        password = connection.pswd_handshake.password
        protocol._persist_noise_psk(
            connection, protocol._noise_psk_key(password), b"p" * 32)
    elif write == "noise pin":
        protocol._pin_client_noise_key(connection, "another key")
    elif write == "intercom pin":
        try:
            protocol._pin_intercom_key(connection, "another key")
        except Exception:
            pass  # a refused pin is reported by the caller
    else:
        protocol.update_last_seen(connection)


@pytest.mark.parametrize("module", [SQLITE, JSON])
@pytest.mark.parametrize("write", WRITES)
def test_no_write_of_the_server_undoes_a_revoke(mesh, module, write):
    """The connection holds a row that it read before the revoke."""
    m = mesh(module).start()
    protocol, connection = m.master.hm_protocol, m.connection
    protocol.last_seen_update_interval = 0
    key = connection.key
    assert connection.resolve_user(protocol.db).api_key == key
    _revoke(module, key)

    _write(m, write)

    row = _row(module)
    assert row.api_key == "revoked"
    assert not row.password
    assert Database(module).get_client_by_api_key(key) is None


@pytest.mark.parametrize("write", WRITES)
def test_no_write_uses_a_stale_lookup_by_access_key(mesh, monkeypatch, write):
    """A backend can cache its lookup by access key, as the Redis plugin does,
    and answer it with the row from before the revoke."""
    m = mesh().start()
    protocol, key = m.master.hm_protocol, m.connection.key
    protocol.last_seen_update_interval = 0
    before = protocol.db.get_client_by_api_key(key)
    monkeypatch.setattr(protocol.db.db, "get_client_by_api_key",
                        lambda _: copy.deepcopy(before))
    _revoke(SQLITE, key)

    _write(m, write)

    assert _row(SQLITE).api_key == "revoked"


def test_a_revoke_during_the_handshake_stays(mesh, monkeypatch):
    m = mesh()
    store = HiveMindListenerProtocol._persist_noise_psk
    revoked = []

    def revoke_then_store(protocol, client, *args):
        if not revoked:
            revoked.append(client.key)
            _revoke(SQLITE, client.key)
        store(protocol, client, *args)

    monkeypatch.setattr(HiveMindListenerProtocol, "_persist_noise_psk",
                        revoke_then_store)
    try:
        m.topology.start_all()
    except Exception:
        pass  # the server refuses the connection of the revoked client

    assert revoked
    revoked_rows = [c for c in Database(SQLITE) if c.api_key == "revoked"]
    assert len(revoked_rows) == 1
    assert Database(SQLITE).get_client_by_api_key(revoked[0]) is None


def test_a_grant_that_is_taken_away_applies_to_the_open_connection(mesh):
    m = mesh().start()
    with Database(SQLITE) as db:
        row = db.get_client_by_api_key(m.connection.key)
        row.can_propagate = False
        db.update_item(row)
    m.expire_row()

    m.sender.send(_wrapped(HiveMessageType.PROPAGATE))

    assert m.received(HiveMessageType.PROPAGATE) == []
    assert m.closed[0][0] == POLICY_KICK_CLOSE_CODE


def _new_key(row):
    """What an admin panel writes for a client that gets another key."""
    row.api_key = "a-new-access-key"
    row.password = "a-new-password-7281"


def _another_client(row):
    """The id belongs to another client, for example after ``migrate-db``."""
    _new_key(row)
    row.name = "bedroom"
    row.can_propagate = row.can_broadcast = row.is_admin = True


@pytest.mark.parametrize("module", [SQLITE, JSON])
@pytest.mark.parametrize("change", [_new_key, _another_client])
@pytest.mark.parametrize("sign", ["message", "keepalive"])
def test_a_row_with_another_key_is_not_the_row_of_the_connection(
        mesh, module, change, sign):
    m = mesh(module).start()
    m.master.hm_protocol.last_seen_update_interval = 0
    with Database(module) as db:
        row = db.get_client_by_id(1)
        change(row)
        db.update_item(row)
    if module == JSON:
        m.master.hm_protocol.db.sync()  # this backend holds its file in memory
    before = _row(module).serialize()
    m.expire_row()

    if sign == "message":
        m.sender.send(_wrapped(HiveMessageType.PROPAGATE))
    else:
        m.master.hm_protocol.update_last_seen(m.connection)

    assert m.closed == [(1008, "invalid api key")]
    assert m.received(HiveMessageType.PROPAGATE) == []
    assert [r["reason"] for r in
            m.master.hm_protocol.get_recent_rejections()] == ["access_key_changed"]
    for write in WRITES:
        _write(m, write)
    assert _row(module).serialize() == before


@pytest.mark.parametrize("step", [
    "_install_client_session", "review", "_apply_utterance_transformers"])
def test_a_row_that_changes_during_a_message_gives_it_no_rights(
        mesh, monkeypatch, step):
    """The server reads the row again at each of these steps when the cached
    row is more than 5 seconds old. The new row belongs to an administrator
    with more message types than the sender has."""
    m = mesh().start()
    protocol, connection = m.master.hm_protocol, m.other._connection
    closed = []
    connection.disconnect = lambda code=1000, reason="": closed.append((code, reason))
    delivered = []
    m.master.agent_protocol.bus.on(UTTERANCE, delivered.append)
    m.master.agent_protocol.bus.on("ovos.admin.only", delivered.append)
    client_id = connection.resolve_user(protocol.db).client_id
    owner = protocol.policy_chain if step == "review" else protocol
    original = getattr(owner, step)

    def change_the_row_first(*args):
        with Database(SQLITE) as db:
            row = db.get_client_by_id(client_id)
            _another_client(row)
            row.allowed_types = [UTTERANCE, "ovos.admin.only"]
            db.update_item(row)
        connection._resolved_user_ts = 0.0
        return original(*args)

    monkeypatch.setattr(owner, step, change_the_row_first)
    msg_type = "ovos.admin.only" if step == "review" else UTTERANCE
    m.other.send(HiveMessage(HiveMessageType.BUS, Message(
        msg_type, {"utterances": ["hi"]},
        {"session": {"session_id": "default"}})))

    assert delivered == []
    user = connection.resolve_user(protocol.db)
    assert (user.api_key, user.allowed_types, user.is_admin,
            user.can_broadcast, user.can_escalate, user.can_propagate) == (
        "a-new-access-key", [], False, False, False, False)
    monkeypatch.undo()
    m.other.send(_wrapped(HiveMessageType.PROPAGATE))
    assert (1008, "invalid api key") in closed
