"""Outbound session_id un-NAT at the bridge (HIVEMIND-BRIDGE-1 §4).

The symmetric counterpart of the inbound NAT (see ``test_session_nat``): the
bus stamps every inbound BUS message with the Layer-1 id
``f"{session_namespace}:{declared}"``. On the way back to the client,
``HiveMindClientConnection.send`` must strip this connection's namespace prefix
so the client only ever sees its OWN declared session_id — the internal
namespace never crosses the wire. Living in core means every agent/binary
protocol plugin inherits it instead of reimplementing an outbound un-NAT.

The un-NAT works on a per-peer deepcopy: the input message is shared across a
fan-out to multiple peers and must never be mutated.
"""
import json
import logging
from unittest.mock import MagicMock

import pytest
from ovos_bus_client.message import Message
from ovos_bus_client.session import Session

from hivemind_bus_client.message import HiveMessage, HiveMessageType

from hivemind_core.protocol import (HiveMindClientConnection,
                                    HiveMindListenerProtocol)


def _make_protocol(node_key="node-A"):
    agent = MagicMock()
    agent.bus = MagicMock()
    agent.get_bus.return_value = agent.bus
    protocol = HiveMindListenerProtocol(agent_protocol=agent, db=MagicMock())
    protocol.identity.public_key = node_key
    return protocol


def _make_client(namespace, key="k", name="sat"):
    client = HiveMindClientConnection(
        key=key,
        send_msg=MagicMock(),
        disconnect=MagicMock(),
        hm_protocol=_make_protocol(),
        sess=Session(session_id="default"),
    )
    client.name = name
    # pin the namespace deterministically (per instance, so two clients in one
    # test keep distinct namespaces) instead of the db-derived derivation
    client.__class__ = type(
        "PinnedNamespaceConnection", (HiveMindClientConnection,),
        {"session_namespace": property(lambda self, _ns=namespace: _ns)})
    return client


def _make_node_client(node_key="node-A", db=True):
    """A connection of the node ``node_key`` with its real namespace."""
    protocol = _make_protocol(node_key)
    if db:
        protocol.db.get_client_by_api_key.return_value.client_id = 7
    else:
        protocol.db = None
    client = HiveMindClientConnection(
        key="k", send_msg=MagicMock(), disconnect=MagicMock(),
        hm_protocol=protocol, sess=Session(session_id="chat"))
    client.name = "sat"
    return client


def _sent_session_id(client):
    """The session_id in the payload actually handed to the transport."""
    payload = client.send_msg.call_args[0][0]
    data = json.loads(payload)
    # HiveMessage.serialize wraps the bus payload under "payload"
    inner = data.get("payload", data)
    return inner["context"]["session"]["session_id"]


def _bus_msg(session_id):
    return HiveMessage(
        HiveMessageType.BUS,
        payload=Message("speak", {"utterance": "hi"},
                        {"session": {"session_id": session_id}}),
    )


def test_namespaced_session_is_unnatted_and_input_not_mutated():
    # FAIL-BEFORE case: a namespaced Layer-1 id must reach the client stripped
    # back to its declared form, AND the shared input message must be untouched.
    client = _make_client("ns1")
    msg = _bus_msg("ns1:default")

    client.send(msg)

    assert _sent_session_id(client) == "default"
    # per-peer copy: the shared input still carries the NATted id
    assert msg.payload.context["session"]["session_id"] == "ns1:default"


def test_two_namespaces_no_cross_contamination():
    a = _make_client("nsA", key="a", name="a")
    b = _make_client("nsB", key="b", name="b")

    # a's own message and b's own message, each namespaced for that peer
    a.send(_bus_msg("nsA:default"))
    b.send(_bus_msg("nsB:kitchen"))

    assert _sent_session_id(a) == "default"
    assert _sent_session_id(b) == "kitchen"


def test_unnamespaced_prefix_sent_unchanged():
    # A colon-bearing session id that this node never namespaced.
    client = _make_client("ns1")
    client.send(_bus_msg("other:default"))
    assert _sent_session_id(client) == "other:default"


def test_admin_bare_session_sent_unchanged():
    client = _make_client("ns1")
    client.send(_bus_msg("default"))
    assert _sent_session_id(client) == "default"


def test_empty_remainder_sent_unchanged():
    client = _make_client("ns1")
    client.send(_bus_msg("ns1:"))
    assert _sent_session_id(client) == "ns1:"


def test_plaintext_ignored_when_unnat_applied():
    # A fan-out caller may pass a pre-serialized plaintext computed from the
    # still-NATted shared message. When the un-NAT applies, that plaintext is
    # wrong for this peer and must be dropped in favour of the un-NATted copy.
    client = _make_client("ns1")
    msg = _bus_msg("ns1:default")
    stale_plaintext = msg.serialize()  # carries ns1:default

    client.send(msg, plaintext=stale_plaintext)

    assert _sent_session_id(client) == "default"


def test_hello_message_unchanged():
    client = _make_client("ns1")
    hello = HiveMessage(HiveMessageType.HELLO, payload={"foo": "bar"})
    client.send(hello)
    # delivered verbatim, no crash on a non-BUS payload
    assert client.send_msg.called


# --- a session of another connection ---------------------------------------
#
# A bus reply can outlive its connection, and a client that reconnects takes
# back the same ``peer`` string, so the reply resolves to the new socket.
# AGENT-1 §3.2 calls it "undeliverable" and says the server SHOULD log it at
# WARNING. The node recognises its own namespaces by their tag, never by shape.
# ``tests/e2e/test_reconnect_namespace_isolation_e2e.py`` runs the same cases
# through the default agent plugin.


def test_session_of_another_connection_is_not_delivered():
    # Not with the old id, and not rewritten to the name of this peer either.
    old, new = _make_node_client(), _make_node_client()
    new.send(_bus_msg(old.layer1_session_id))
    assert new.send_msg.call_args_list == []


def test_session_of_another_connection_without_db_row_is_not_delivered():
    old, new = _make_node_client(db=False), _make_node_client()
    new.send(_bus_msg(old.layer1_session_id))
    assert new.send_msg.call_args_list == []


def test_drop_is_logged_at_warning(caplog):
    old, new = _make_node_client(), _make_node_client()
    msg = HiveMessage(
        HiveMessageType.BUS,
        payload=Message("speak", {"utterance": "hi"},
                        {"session": {"session_id": old.layer1_session_id},
                         "destination": "sat::chat"}),
    )

    with caplog.at_level(logging.WARNING, logger="hivemind_core.protocol"):
        new.send(msg)

    text, = [r.getMessage() for r in caplog.records
             if r.levelno == logging.WARNING]
    assert old.layer1_session_id in text
    assert "sat::chat" in text


def test_own_namespace_is_delivered():
    client = _make_node_client()
    client.send(_bus_msg(client.layer1_session_id))
    assert _sent_session_id(client) == "chat"


def test_namespace_of_another_node_is_delivered():
    # A relay declares the session ids of its own node, and the agent plugin
    # has already removed the prefix of this connection.
    relay_id = _make_node_client(node_key="node-B").layer1_session_id
    client = _make_node_client()
    client.send(_bus_msg(relay_id))
    assert _sent_session_id(client) == relay_id


@pytest.mark.parametrize("name", [
    "0123456789abcdef:call42",
    "0123456789abcdef0123456789abcdef:call42",
])
def test_hex_shaped_declared_name_is_delivered(name):
    client = _make_node_client()
    client.send(_bus_msg(name))
    assert _sent_session_id(client) == name


def test_node_without_a_public_key_drops_nothing():
    # Every node without a key would compute the same tag.
    relay_id = _make_node_client(node_key=None).layer1_session_id
    client = _make_node_client(node_key=None)
    client.send(_bus_msg(relay_id))
    assert _sent_session_id(client) == relay_id


def test_admin_receives_any_session_id_unchanged():
    other, admin = _make_node_client(), _make_node_client()
    admin.is_admin = True
    admin.send(_bus_msg(other.layer1_session_id))
    assert _sent_session_id(admin) == other.layer1_session_id
