"""A HELLO session that names no ``session_id`` keeps the id of the
connection (HIVEMIND-BRIDGE-1 §4, §4.1). The result must not depend on what
``Session.deserialize`` gives for a carrier with no id: a random uuid, or
the reserved ``default``.
"""
import copy
from unittest.mock import MagicMock

import pytest
from ovos_bus_client.message import Message
from ovos_bus_client.session import Session

import hivemind_core.protocol as protocol_module
from hivemind_bus_client import HiveMessage, HiveMessageType
from hivemind_core.protocol import (HiveMindClientConnection,
                                    HiveMindListenerProtocol)

CONNECTION_ID = "conn-421"


@pytest.fixture(params=["as_installed", "no_id_gives_default"])
def deserialize_mode(request, monkeypatch):
    if request.param == "no_id_gives_default":
        real = Session.deserialize

        def deserialize(carrier):
            sess = real(carrier)
            if isinstance(carrier, dict):
                declared = carrier.get("session_id")
                if not (isinstance(declared, str) and declared):
                    sess.session_id = "default"
            return sess

        fake = MagicMock(wraps=Session)
        fake.deserialize = deserialize
        monkeypatch.setattr(protocol_module, "Session", fake)
    return request.param


def _make_protocol():
    agent = MagicMock()
    agent.bus = MagicMock()
    agent.get_bus.return_value = agent.bus
    agent.callbacks = MagicMock()
    db = MagicMock()
    db.get_client_by_api_key.return_value = None
    return HiveMindListenerProtocol(agent_protocol=agent, db=db)


def _make_client(protocol, is_admin=False, key="test-key", name="test-client",
                 session_id=CONNECTION_ID):
    client = HiveMindClientConnection(
        key=key, send_msg=MagicMock(), disconnect=MagicMock(),
        hm_protocol=protocol, sess=Session(session_id=session_id))
    client.name = name
    client.is_admin = is_admin
    client.allowed_types = ["recognizer_loop:utterance"]
    client.noise_transport = MagicMock()  # the handshake is complete
    return client


def _hello(protocol, client, session):
    payload = {"session": session}
    protocol.handle_hello_message(
        HiveMessage(HiveMessageType.HELLO, payload), client)
    return payload


def _inject_session_id(protocol, client):
    message = protocol._install_client_session(
        Message("recognizer_loop:utterance", {"utterances": ["hi"]}), client)
    return message.context["session"]["session_id"]


@pytest.mark.parametrize("is_admin", [True, False])
def test_hello_without_id_keeps_connection_id(deserialize_mode, is_admin):
    protocol = _make_protocol()
    client = _make_client(protocol, is_admin=is_admin)

    _hello(protocol, client, {"lang": "pt-PT"})

    assert client.sess.session_id == CONNECTION_ID
    assert client.sess.lang == "pt-PT"


def test_non_admin_layer1_id_follows_connection_id(deserialize_mode):
    protocol = _make_protocol()
    client = _make_client(protocol)
    _hello(protocol, client, {"lang": "pt-PT"})

    session_id = _inject_session_id(protocol, client)

    assert session_id == f"{client.session_namespace}:{CONNECTION_ID}"
    assert session_id != f"{client.session_namespace}:default"


def test_two_connections_of_one_identity_get_two_layer1_ids(deserialize_mode):
    protocol = _make_protocol()
    protocol.db.get_client_by_api_key.return_value = MagicMock(
        client_id=7, is_admin=False)
    first = _make_client(protocol, session_id="conn-a")
    second = _make_client(protocol, session_id="conn-b")
    _hello(protocol, first, {"lang": "pt-PT"})
    _hello(protocol, second, {"lang": "pt-PT"})

    assert (_inject_session_id(protocol, first)
            == f"{first.session_namespace}:conn-a")
    assert (_inject_session_id(protocol, second)
            == f"{second.session_namespace}:conn-b")
    assert first.session_namespace != second.session_namespace


@pytest.mark.parametrize("empty_id", [None, "", 0, False, [], 5, True, 3.5,
                                      ["default"], {"id": "default"}])
def test_id_that_is_no_name_is_as_absent_key(deserialize_mode, empty_id):
    protocol = _make_protocol()
    client = _make_client(protocol)

    _hello(protocol, client, {"session_id": empty_id, "lang": "pt-PT"})

    assert client.sess.session_id == CONNECTION_ID
    assert client.sess.lang == "pt-PT"


def test_admin_hello_naming_default_gets_default(deserialize_mode):
    protocol = _make_protocol()
    client = _make_client(protocol, is_admin=True)

    _hello(protocol, client, {"session_id": "default"})

    assert client.sess.session_id == "default"


def test_non_admin_hello_naming_default_is_translated(deserialize_mode):
    protocol = _make_protocol()
    client = _make_client(protocol)

    _hello(protocol, client, {"session_id": "default"})

    assert client.sess.session_id == "default"
    assert (_inject_session_id(protocol, client)
            == f"{client.session_namespace}:default")


def test_hello_naming_an_id_gets_that_id(deserialize_mode):
    protocol = _make_protocol()
    client = _make_client(protocol)

    _hello(protocol, client, {"session_id": "abc"})

    assert client.sess.session_id == "abc"


def test_handler_does_not_change_the_peer_payload(deserialize_mode):
    protocol = _make_protocol()
    client = _make_client(protocol)
    sent = {"session": {"lang": "pt-PT"}}
    expected = copy.deepcopy(sent)

    protocol.handle_hello_message(
        HiveMessage(HiveMessageType.HELLO, sent), client)

    assert sent == expected


def test_string_session_is_denied(deserialize_mode):
    protocol = _make_protocol()
    client = _make_client(protocol)
    protocol._send_denied = MagicMock()

    _hello(protocol, client, "not-a-session")

    protocol._send_denied.assert_called_once()
    assert client.sess.session_id == CONNECTION_ID
