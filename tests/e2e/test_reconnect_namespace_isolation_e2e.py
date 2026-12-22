"""End-to-end coverage for T-7192's live-stage gap: a bus reply that is
delayed across a clean disconnect/reconnect and still carries the OLD
connection's Layer-1 session namespace.

Mirrors ``tests/test_session_unnat_outbound.py`` (unit-level, a bare
``HiveMindClientConnection``) but drives the scenario through two real
connections wired by hivescope, so the reverse-routing path in
``TestAgentProtocol.handle_internal_mycroft`` is exercised too, not just
``HiveMindClientConnection.send()`` in isolation.

HIVEMIND-AGENT-1 §3.2:

    A peer identity is per connection by design (HIVEMIND-BRIDGE-1 §3.1),
    so a peer that reconnects is a new peer, and a delayed Layer-1 event
    addressed to its former identity is undeliverable. [...] When the server
    determines that a response is addressed to a peer and the `destination`
    resolves to no connected peer, it SHOULD log the undelivered response at
    WARNING, naming the `destination` it could not resolve and the session
    when the response carries one. No peer can observe this, so it is a duty
    to the operator and not a wire conformance point.

The only observable the drop leaves is therefore the server's own log record.

What makes the peer key recycle, and what does not
---------------------------------------------------
``HiveMindClientConnection.peer`` is ``f"{name}::{session_id}{suffix}"``
(HiveMind-core's ``protocol.py``) -- it carries the connection's declared
NAME and declared SESSION_ID, never its access key. The unit-level cells
this file mirrors use two bare ``HiveMindClientConnection`` objects of one
node. So the two live connections below are built as two
independent devices (independent identity, independent access key --
avoiding the server's TOFU Noise-key pin and PSK cache, which are keyed to
the DB row and are a different, unrelated conformance surface) that happen
to declare the same name and the same session_id. That is sufficient to
recycle the peer key, so a late reply resolves to the second connection.

A single ``SatelliteNode`` cannot be reconnected to model this: its
``HiveMindSlaveProtocol`` latches ``_noise_established`` and
``InProcessHiveShim.handshake_event`` for the object's lifetime, so a
second ``connect()`` call skips the Noise handshake and the slave never
re-sends its own HELLO -- the master-side connection would be stuck on the
placeholder session ``connect_satellite`` assigns it, not the declared
session_id a real second connection presents. A second, independently
created ``SatelliteNode`` runs its own handshake and HELLO for real.

The default agent plugin
------------------------
``OVOSAgentProtocol`` removes the namespace of the receiving connection before
it calls ``client.send()``, so core sees the name the client declared.
``TestAgentProtocol`` does not. The tests at the end of the file therefore run
on the real plugin.
"""
import logging

import pytest
from ovos_bus_client.message import Message
from hivemind_bus_client.message import HiveMessageType

from hivemind_ovos_agent_plugin import OVOSAgentProtocol
from hivescope.node import MasterNode, SatelliteNode
from ovos_utils.fakebus import FakeBus


def _reconnect_same_peer(master: MasterNode, old: SatelliteNode) -> SatelliteNode:
    """Disconnect ``old`` cleanly and connect a second, independent satellite
    that declares the same name and the same session_id, recycling the peer
    key the first connection held.
    """
    peer = old.peer  # SatelliteNode.peer reads _connection, which disconnect() clears
    old_session_id = old.shim.session_id
    old.disconnect()
    assert peer not in master.hm_protocol.clients, (
        "a clean disconnect must pop the old connection before the peer "
        "key can be recycled"
    )

    new = SatelliteNode.create(old.name)
    # InProcessHiveShim.session_id has no public setter: the shim mints its
    # own uuid4 session_id at construction, and a device reconnecting with
    # the session_id it already declared is exactly the case under test.
    new.shim._session_id = old_session_id
    new.connect(master, is_admin=False)
    assert new.peer == peer, (
        f"test setup did not recycle the peer key: old={peer!r} "
        f"new={new.peer!r}"
    )
    return new


def test_delayed_reply_across_reconnect_reaches_nobody_and_is_logged(caplog):
    """A reply addressed to a Layer-1 session whose connection is gone is
    dropped, not delivered through the peer key a reconnect recycled, and
    the drop is logged at WARNING naming the session and the destination.
    """
    m = MasterNode.create("M0")
    s_old = SatelliteNode.create("S0")
    s_new = None
    try:
        s_old.connect(m, is_admin=False)
        peer = s_old.peer
        old_conn = m.hm_protocol.clients[peer]
        old_layer1 = old_conn.layer1_session_id  # f"{old_namespace}:{declared}"

        s_new = _reconnect_same_peer(m, s_old)
        new_conn = m.hm_protocol.clients[peer]
        assert new_conn is not old_conn
        assert new_conn.session_namespace != old_conn.session_namespace, (
            "the reconnected connection must mint its own Layer-1 "
            "namespace; a shared one is the T-6696 defect this guard exists "
            "to close"
        )

        caplog.set_level(logging.WARNING, logger="hivemind_core.protocol")
        m.emit_on_bus(Message(
            "speak",
            data={"utterance": "a stale reply for the device that left"},
            context={"destination": peer, "session": {"session_id": old_layer1}},
        ))

        recv = s_new.recorder.wait_for(HiveMessageType.BUS.value, direction="in",
                                       timeout=1.0)
        assert recv is None, (
            f"the reconnected peer must receive NOTHING for a reply "
            f"addressed to the recycled peer key under the old namespace, "
            f"got: {recv}"
        )

        warnings = [r.getMessage() for r in caplog.records
                   if r.name == "hivemind_core.protocol"
                   and r.levelno == logging.WARNING]
        assert any(old_layer1 in msg and peer in msg for msg in warnings), (
            f"expected a WARNING naming the unresolved session {old_layer1!r} "
            f"and destination {peer!r}; got: {warnings}"
        )
    finally:
        s_old.disconnect()
        s_old.cleanup()
        if s_new is not None:
            s_new.disconnect()
            s_new.cleanup()
        m.cleanup()


def test_reply_carrying_new_namespace_still_arrives_after_reconnect():
    """Control: a reply correctly addressed under the RECONNECTED
    connection's own Layer-1 session still arrives, with the client's own
    declared session_id restored (HIVEMIND-BRIDGE-1 §4 outbound MUST).

    Without this control, a cell that dropped every reply after any
    reconnect -- not just one carrying a foreign namespace -- would also
    pass the test above.
    """
    m = MasterNode.create("M0")
    s_old = SatelliteNode.create("S0")
    s_new = None
    try:
        s_old.connect(m, is_admin=False)
        peer = s_old.peer

        s_new = _reconnect_same_peer(m, s_old)
        new_conn = m.hm_protocol.clients[peer]
        new_layer1 = new_conn.layer1_session_id
        declared = s_new.shim.session_id

        m.emit_on_bus(Message(
            "speak",
            data={"utterance": "a fresh reply for the device that is here"},
            context={"destination": peer, "session": {"session_id": new_layer1}},
        ))

        recv = s_new.recorder.wait_for(HiveMessageType.BUS.value, direction="in",
                                       timeout=2.0)
        assert recv is not None, "the reconnected peer must receive its own reply"

        payload = recv.payload if isinstance(recv.payload, dict) else {}
        actual_sid = (payload.get("context") or {}).get("session", {}).get("session_id")
        assert actual_sid == declared, (
            f"BRIDGE-1 §4 outbound MUST: the client must see the session_id "
            f"it declared, not the internal namespace; expected {declared!r}, "
            f"got {actual_sid!r}"
        )
    finally:
        s_old.disconnect()
        s_old.cleanup()
        if s_new is not None:
            s_new.disconnect()
            s_new.cleanup()
        m.cleanup()


class _InProcessBus:
    """A ``FakeBus`` that ``OVOSAgentProtocol`` keeps: it replaces an instance
    of ``FakeBus`` with a websocket client."""

    def __init__(self):
        self._bus = FakeBus()
        self.on = self._bus.on
        self.remove = self._bus.remove
        self.emit = self._bus.emit


@pytest.fixture
def ovos_master():
    """A master on the real OVOS agent plugin, with a skill that answers."""
    bus = _InProcessBus()
    master = MasterNode.create("M0", agent_protocol=OVOSAgentProtocol(bus=bus))
    master.requests = []

    def answer(message):
        master.requests.append(message)
        bus.emit(message.reply("speak", {"utterance": "done"}))

    bus.on("recognizer_loop:utterance", answer)
    yield master
    master.cleanup()


def _utterance(session_id):
    return Message("recognizer_loop:utterance", {"utterances": ["hi"]},
                   {"session": {"session_id": session_id}})


def _speak_session_ids(satellite):
    return [r.payload["context"]["session"]["session_id"]
            for r in satellite.recorder.snapshot()
            if r.direction == "in" and r.msg_type == HiveMessageType.BUS.value
            and r.payload["type"] == "speak"]


def _warnings_naming(caplog, session_id):
    return [r.getMessage() for r in caplog.records
            if r.name == "hivemind_core.protocol"
            and r.levelno == logging.WARNING
            and session_id in r.getMessage()]


@pytest.mark.parametrize("declared", [
    "0123456789abcdef:call42",
    "0123456789abcdef0123456789abcdef:call42",
    "kitchen",
])
def test_ovos_agent_answers_the_name_the_client_declared(ovos_master, declared):
    satellite = SatelliteNode.create("S0")
    try:
        satellite.connect(ovos_master, allowed_types=["recognizer_loop:utterance"])
        satellite.send(_utterance(declared))
        assert _speak_session_ids(satellite) == [declared]
    finally:
        satellite.disconnect()
        satellite.cleanup()


def test_ovos_agent_answers_a_relay(ovos_master):
    """The relay declares the Layer-1 id its own node gave to a satellite."""
    relay = MasterNode.create("R0")
    leaf = SatelliteNode.create("S0")
    relay_client = SatelliteNode.create("R0-client")
    try:
        leaf.connect(relay)
        relay_client.connect(ovos_master,
                             allowed_types=["recognizer_loop:utterance"])
        leaf_id = relay.hm_protocol.clients[leaf.peer].layer1_session_id
        relay_client.send(_utterance(leaf_id))
        assert _speak_session_ids(relay_client) == [leaf_id]
    finally:
        for node in (leaf, relay_client):
            node.disconnect()
            node.cleanup()
        relay.cleanup()


def test_ovos_agent_late_reply_is_dropped_after_a_reconnect(ovos_master, caplog):
    old = SatelliteNode.create("S0")
    new = None
    try:
        old.connect(ovos_master, allowed_types=["recognizer_loop:utterance"])
        old.send(_utterance(old.shim.session_id))
        request, = ovos_master.requests
        new = _reconnect_same_peer(ovos_master, old)

        caplog.set_level(logging.WARNING, logger="hivemind_core.protocol")
        ovos_master.emit_on_bus(request.reply("speak", {"utterance": "late"}))

        assert _speak_session_ids(new) == []
        warning, = _warnings_naming(
            caplog, request.context["session"]["session_id"])
        assert new.peer in warning
    finally:
        for node in filter(None, (old, new)):
            node.disconnect()
            node.cleanup()


def test_downstream_send_with_the_session_of_another_live_peer_is_dropped(
        ovos_master, caplog):
    """No reconnect: ``hive.send.downstream`` names B and carries A's session."""
    a, b = SatelliteNode.create("A"), SatelliteNode.create("B")
    try:
        a.connect(ovos_master)
        b.connect(ovos_master)
        a_id = ovos_master.hm_protocol.clients[a.peer].layer1_session_id
        payload = Message("speak", {"utterance": "hi"},
                          {"session": {"session_id": a_id}})

        caplog.set_level(logging.WARNING, logger="hivemind_core.protocol")
        ovos_master.emit_on_bus(Message("hive.send.downstream", {
            "msg_type": HiveMessageType.BUS.value, "peer": b.peer,
            "payload": payload.as_dict}))

        assert _speak_session_ids(b) == []
        warning, = _warnings_naming(caplog, a_id)
        assert b.peer in warning
        assert "reconnect" not in warning
    finally:
        for node in (a, b):
            node.disconnect()
            node.cleanup()
