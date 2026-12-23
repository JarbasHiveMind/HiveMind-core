"""The durable session namespace of a client (HIVEMIND-BRIDGE-1 §4).

A non-admin's declared session_id is NATted at the inbound boundary to
``f"{namespace}:{declared_id}"``. The one live connection that holds the
durable identity of its client uses a namespace derived from the database row
and the persistent public key of the node, so it survives a reconnect and a
restart. Every other connection uses its own ``conn_nonce``.

``tests/e2e/test_resume_one_live_connection_e2e.py`` runs the same rule over
real handshakes.
"""
from unittest.mock import MagicMock

import pytest
from hivemind_bus_client.message import HiveMessage, HiveMessageType
from hivemind_plugin_manager.database import Client
from ovos_bus_client.session import Session

from hivemind_core.protocol import (CascadeCollector, HiveMindClientConnection,
                                    HiveMindListenerProtocol)

PINNED = "pinned-noise-key"


def _protocol(client_id=7, public_key="node-A", pin=PINNED):
    agent = MagicMock()
    db = MagicMock()
    db.get_client_by_api_key.return_value = Client(
        client_id=client_id, api_key="access-key",
        metadata={"noise_pubkey": pin} if pin else {})
    protocol = HiveMindListenerProtocol(agent_protocol=agent, db=db)
    protocol.identity = MagicMock(public_key=public_key)
    return protocol


def _connect(protocol, noise_key=PINNED, session_id="kitchen"):
    """A connection that sent HELLO after a handshake with ``noise_key``, or
    before any handshake when it is None."""
    client = HiveMindClientConnection(
        key="access-key", name="sat", send_msg=MagicMock(), disconnect=MagicMock(),
        handshake=MagicMock(), hm_protocol=protocol)
    if noise_key is not None:
        client.noise_transport = MagicMock(remote_static_key=noise_key)
    protocol.handle_hello_message(
        HiveMessage(HiveMessageType.HELLO,
                    {"session": Session(session_id).serialize()}), client)
    return client


def _is_durable(client):
    return client.session_namespace != client.conn_nonce


def test_namespace_survives_reconnect():
    protocol = _protocol()
    first = _connect(protocol)
    protocol.handle_client_disconnected(first)
    second = _connect(protocol)

    assert _is_durable(second)
    assert second.layer1_session_id == first.layer1_session_id
    assert second.peer == first.peer


def test_namespace_survives_a_restart_and_is_not_linkable_across_nodes():
    same_a, same_b = _connect(_protocol()), _connect(_protocol())
    other_node = _connect(_protocol(public_key="node-B"))
    other_client = _connect(_protocol(client_id=8))

    assert same_a.session_namespace == same_b.session_namespace
    assert len({c.session_namespace
                for c in (same_a, other_node, other_client)}) == 3


def test_namespace_does_not_carry_the_access_key():
    assert "access-key" not in _connect(_protocol()).session_namespace


@pytest.mark.parametrize("noise_key, pin", [
    ("another-noise-key", PINNED),  # the pin changed after the handshake
    (PINNED, None),                 # no pin is recorded
    ("", None),                     # neither a key nor a pin
])
def test_an_unproven_key_gets_no_durable_identity(noise_key, pin):
    protocol = _protocol(pin=pin)
    client = _connect(protocol, noise_key=noise_key)

    assert not _is_durable(client)
    assert client.peer != "sat::kitchen"
    assert protocol.clients == {client.peer: client}


def test_a_hello_before_the_handshake_does_not_decide():
    protocol = _protocol()
    client = _connect(protocol, noise_key=None)
    client.noise_transport = MagicMock(remote_static_key=PINNED)
    protocol.handle_hello_message(
        HiveMessage(HiveMessageType.HELLO, {"session": {"session_id": "kitchen"}}),
        client)

    assert _is_durable(client)
    assert protocol.clients == {"sat::kitchen": client}


def test_a_connection_that_sent_no_hello_is_private():
    protocol = _protocol()
    client = HiveMindClientConnection(
        key="access-key", send_msg=MagicMock(), disconnect=MagicMock(),
        handshake=MagicMock(), hm_protocol=protocol)
    assert client.session_namespace == client.conn_nonce


def test_an_unreachable_database_gives_a_private_session():
    protocol = _protocol()
    protocol.db.get_client_by_api_key.side_effect = ConnectionError("down")
    client = _connect(protocol)

    assert not _is_durable(client)
    assert protocol.clients == {client.peer: client}


def test_a_second_live_connection_with_another_session_name_is_private():
    """One message can declare the session name of the other connection."""
    protocol = _protocol()
    first = _connect(protocol, session_id="kitchen")
    second = _connect(protocol, session_id="livingroom")

    assert (protocol._layer1_session_id(first, False, "shared-name")
            != protocol._layer1_session_id(second, False, "shared-name"))


def test_a_closing_connection_does_not_remove_its_successor():
    """The successor can arrive on another thread while the old connection
    is being torn down; the disconnect callback is that moment."""
    protocol = _protocol()
    first = _connect(protocol)
    successor = []
    protocol.callbacks.on_disconnect = \
        lambda _: successor.append(_connect(protocol))

    protocol.handle_client_disconnected(first)

    assert protocol.clients == {"sat::kitchen": successor[0]}
    assert _is_durable(successor[0])


def test_a_closing_connection_keeps_the_pending_queries_of_its_successor():
    """Both have the same peer id, and the answers are routed by peer id."""
    protocol = _protocol()
    first = _connect(protocol)

    def successor_asks(_):
        successor = _connect(protocol)
        protocol._record_outstanding_query("query", successor.peer)
        protocol._pending_cascades["cascade"] = CascadeCollector(
            query_id="cascade", originator_peer=successor.peer)

    protocol.callbacks.on_disconnect = successor_asks
    protocol.handle_client_disconnected(first)

    assert protocol._outstanding_return_path("query") == "sat::kitchen"
    assert list(protocol._pending_cascades) == ["cascade"]


def test_admin_branch_unchanged():
    client = _connect(_protocol())
    assert HiveMindListenerProtocol._layer1_session_id(
        client, is_admin=True, declared_id="default") == "default"
