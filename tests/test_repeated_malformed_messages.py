"""A peer that repeats malformed messages keeps its connection (HIVEMIND-MSG-1
§3 and §6). Above a limit in one window the server drops them in silence, and
writes one line with their count."""
import json
from unittest.mock import MagicMock, patch

import pytest
from ovos_bus_client.session import Session

from hivemind_core.config import _DEFAULT
from hivemind_core.protocol import (HiveMindClientConnection,
                                    HiveMindListenerProtocol)

WRONG_PAYLOAD = json.dumps({"msg_type": "query", "payload": [1]})
UNREADABLE = "not json"


def _connect(config):
    db = MagicMock()
    db.get_client_by_api_key.return_value = MagicMock(api_key="test-key", is_admin=False)
    with patch("hivemind_core.protocol.get_server_config", return_value=config):
        protocol = HiveMindListenerProtocol(agent_protocol=MagicMock(), db=db)
        client = HiveMindClientConnection(
            key="test-key", send_msg=MagicMock(), disconnect=MagicMock(),
            hm_protocol=protocol, sess=Session("a-session"), handshake=MagicMock(pubkey="k"),
            pswd_handshake=MagicMock())
        protocol.handle_new_client(client)
    client.noise_transport = MagicMock()
    return protocol, client


@pytest.fixture
def clock():
    with patch("hivemind_core.protocol.time.monotonic", return_value=1000.0) as now:
        yield now


@pytest.fixture
def warnings():
    with patch("hivemind_core.protocol.LOG.warning") as warning:
        yield lambda: [c.args[0] for c in warning.call_args_list if "malformed" in c.args[0]]


def _receive(protocol, client, frame):
    client.noise_transport.decrypt_frame.return_value = frame
    message = client.decode(b"noise-frame")
    if message is not None:
        protocol.handle_message(message, client)


def _replies(client):
    return client.noise_transport.send_message.call_count


def test_the_default_answers_ten_in_a_minute(clock, warnings):
    assert _DEFAULT["malformed_message_limit"] == 10
    assert _DEFAULT["malformed_message_window"] == 60
    protocol, client = _connect({})

    for _ in range(500):
        _receive(protocol, client, WRONG_PAYLOAD)

    assert _replies(client) == 10
    assert len(warnings()) == 10
    client.disconnect.assert_not_called()
    assert protocol.get_recent_rejections() == []


def test_the_next_window_starts_with_the_count_of_the_last_one(clock, warnings):
    protocol, client = _connect({"malformed_message_limit": 2, "malformed_message_window": 5})
    for _ in range(7):
        _receive(protocol, client, WRONG_PAYLOAD)
    clock.return_value += 5

    _receive(protocol, client, WRONG_PAYLOAD)

    assert _replies(client) == 3
    assert len(warnings()) == 4
    assert "dropped 7 malformed messages" in warnings()[2]
    assert "the last 5 without a reply" in warnings()[2]


def test_a_disconnect_writes_the_count(clock, warnings):
    protocol, client = _connect({"malformed_message_limit": 2})
    for _ in range(3):
        _receive(protocol, client, UNREADABLE)

    protocol.handle_client_disconnected(client)
    protocol.handle_client_disconnected(client)

    assert len(warnings()) == 3
    assert "dropped 3 malformed messages" in warnings()[2]


def test_a_window_below_the_limit_writes_no_count(clock, warnings):
    protocol, client = _connect({"malformed_message_limit": 2})
    _receive(protocol, client, UNREADABLE)
    _receive(protocol, client, WRONG_PAYLOAD)

    protocol.handle_client_disconnected(client)

    assert len(warnings()) == 2


def test_unreadable_messages_count_too(clock, warnings):
    protocol, client = _connect({"malformed_message_limit": 2})
    for frame in (UNREADABLE, UNREADABLE, UNREADABLE, WRONG_PAYLOAD):
        _receive(protocol, client, frame)
    client.noise_transport.decrypt_frame.side_effect = UnicodeDecodeError(
        "utf-8", b"\xff", 0, 1, "invalid start byte")
    assert client.decode(b"noise-frame") is None

    assert _replies(client) == 0
    assert len(warnings()) == 2


def test_another_connection_has_its_own_count(clock, warnings):
    config = {"malformed_message_limit": 1}
    (protocol, client), (other_protocol, other) = _connect(config), _connect(config)
    _receive(protocol, client, WRONG_PAYLOAD)
    _receive(protocol, client, WRONG_PAYLOAD)

    _receive(other_protocol, other, WRONG_PAYLOAD)

    assert (_replies(client), _replies(other)) == (1, 1)


def test_zero_answers_all(clock, warnings):
    protocol, client = _connect({"malformed_message_limit": 0})
    for _ in range(50):
        _receive(protocol, client, WRONG_PAYLOAD)

    assert _replies(client) == 50
    assert len(warnings()) == 50


def test_a_good_message_is_handled_above_the_limit(clock):
    protocol, client = _connect({"malformed_message_limit": 1})
    protocol.handle_bus_message = MagicMock()
    for _ in range(3):
        _receive(protocol, client, WRONG_PAYLOAD)

    _receive(protocol, client, json.dumps(
        {"msg_type": "bus", "payload": {"type": "speak", "data": {}, "context": {}}}))

    protocol.handle_bus_message.assert_called_once()
