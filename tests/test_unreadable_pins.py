"""What the server pins for a client, and when it must not pin.

The database is the released SQLite plugin. It reports a failed read as an
empty result, and a failed read is not "no pin".
"""
from unittest.mock import MagicMock, patch

import pytest
from Cryptodome.PublicKey import ECC, RSA
from hivemind_bus_client.message import HiveMessage, HiveMessageType
from hivemind_core.database import ClientDatabase
from hivemind_core.protocol import (NOISE_PATTERNS, NOISE_SUITES,
                                    HiveMindClientConnection,
                                    HiveMindListenerProtocol)

KEY = "access-key"
SQLITE = "hivemind-sqlite-db-plugin"
RSA_KEY = RSA.generate(1024)
PUBLIC_KEY = RSA_KEY.public_key().export_key().decode()


@pytest.fixture
def db():
    database = ClientDatabase({"module": SQLITE, SQLITE: {"name": "pins"}})
    database.add_client("kitchen", KEY, password="a-long-password",
                        metadata={"noise_pubkey": "pinned"})
    return database


@pytest.fixture
def protocol(db):
    agent = MagicMock()
    agent.get_bus.return_value = agent.bus
    return HiveMindListenerProtocol(agent_protocol=agent, db=db)


@pytest.fixture
def client(protocol):
    connection = HiveMindClientConnection(
        key=KEY, name="kitchen", send_msg=MagicMock(), disconnect=MagicMock(),
        pswd_handshake=MagicMock(password="a-long-password"),
        hm_protocol=protocol)
    protocol._prewarm_noise_psk = MagicMock()
    return connection


def _metadata(db):
    return db.get_client_by_api_key(KEY).metadata


class _Outage:
    """The table is not there, so each query of the plugin fails."""

    def __init__(self, db):
        self.db = db

    def __enter__(self):
        self.db.db.conn.execute("ALTER TABLE clients RENAME TO away")

    def __exit__(self, *_):
        self.db.db.conn.execute("ALTER TABLE away RENAME TO clients")


class _Raises:
    """A backend that raises on a failed read."""

    def __init__(self, db):
        self.patch = patch.object(db.db, "get_client_by_api_key",
                                  side_effect=OSError("database down"))

    def __enter__(self):
        self.patch.start()

    def __exit__(self, *_):
        self.patch.stop()


outages = pytest.mark.parametrize("outage", [_Outage, _Raises])


def _assert_asked_to_try_again(client):
    """1008 tells a client that its identity is refused, and it stops."""
    client.disconnect.assert_called_once_with(1011, "client database unavailable")
    assert client.noise_transport is None


@outages
def test_a_new_connection_is_refused_when_the_pin_is_unreadable(
        db, protocol, client, outage):
    with outage(db):
        protocol.handle_new_client(client)

    _assert_asked_to_try_again(client)
    assert client._handshake_payload is None


@outages
def test_the_first_noise_message_is_refused_when_the_pin_is_unreadable(
        db, protocol, client, outage):
    protocol.handle_new_client(client)
    message = HiveMessage(HiveMessageType.HANDSHAKE, {"noise": {
        "msg": "00", "pattern": NOISE_PATTERNS[0], "suite": NOISE_SUITES[0]}})

    with outage(db):
        protocol.handle_handshake_message(message, client)

    _assert_asked_to_try_again(client)


@outages
def test_another_noise_key_is_not_accepted_when_the_pin_is_unreadable(
        db, protocol, client, outage):
    client.noise_handshake = MagicMock()
    with patch("hivemind_core.protocol.NoiseTransport",
               return_value=MagicMock(remote_static_key="another")):
        with outage(db):
            protocol._finish_noise_handshake(client)

    _assert_asked_to_try_again(client)
    assert _metadata(db)["noise_pubkey"] == "pinned"


def _hello(protocol, client, pubkey):
    client.noise_transport = MagicMock()
    protocol.handle_hello_message(
        HiveMessage(HiveMessageType.HELLO, {"pubkey": pubkey}), client)


@pytest.mark.parametrize("pubkey", [
    "evil\u2028key",
    "xxx",
    7,
    {"key": PUBLIC_KEY},
    PUBLIC_KEY + "\nmore",
    PUBLIC_KEY.replace("\n", "\u2028"),
    "-----BEGIN PUBLIC KEY-----\nAAAA\n-----END PUBLIC KEY-----",
    RSA_KEY.export_key().decode(),
    ECC.generate(curve="P-256").public_key().export_key(format="PEM"),
], ids=["separator", "word", "number", "object", "trailing text",
        "separators in a key", "no key inside", "private key", "not RSA"])
def test_a_value_that_is_no_public_key_is_not_pinned(db, protocol, client, pubkey):
    _hello(protocol, client, pubkey)

    assert "intercom_pubkey" not in _metadata(db)
    assert protocol.trusted_pubkeys == {}
    assert client.pub_key is None
    # the key is optional, so the client stays a member
    assert protocol.clients == {client.peer: client}
    client.disconnect.assert_not_called()


@pytest.mark.parametrize("text", [PUBLIC_KEY, PUBLIC_KEY + "\n",
                                  PUBLIC_KEY.replace("\n", "\r\n")],
                         ids=["export", "file", "crlf"])
def test_a_public_key_is_pinned_as_it_was_sent(db, protocol, client, text):
    _hello(protocol, client, text)

    assert _metadata(db)["intercom_pubkey"] == text
    assert client.pub_key == text


def test_an_empty_key_does_not_take_the_pin(db, protocol, client):
    """A client without INTERCOM sends an empty string."""
    _hello(protocol, client, "")
    assert "intercom_pubkey" not in _metadata(db)

    _hello(protocol, client, PUBLIC_KEY)
    assert _metadata(db)["intercom_pubkey"] == PUBLIC_KEY


def test_an_empty_pin_in_the_database_is_no_pin(db, protocol, client):
    row = db.get_client_by_api_key(KEY)
    row.metadata["intercom_pubkey"] = ""
    db.update_item(row)

    _hello(protocol, client, PUBLIC_KEY)

    assert _metadata(db)["intercom_pubkey"] == PUBLIC_KEY
