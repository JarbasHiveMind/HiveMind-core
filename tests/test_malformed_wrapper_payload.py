"""A peer can send a frame whose payload can not be reconstructed.

HIVEMIND-MSG-1 §4: the payload of a QUERY, BROADCAST, PROPAGATE, ESCALATE or
CASCADE IS a nested ``HiveMessage``, and the payload of a BUS or SHARED_BUS is
a bus ``Message``. ``HiveMessage.payload`` rebuilds those on access, and
rendering any message rebuilds it again through ``as_json``. Any payload of
the wrong shape makes one of them raise — ``TypeError`` for a bus ``Message``
dict where a nested envelope belongs, ``KeyError`` for a bus payload with no
``type``, ``AssertionError`` for a payload that is not a dict — so the node
catches ``Exception``, not one type.

That is the sender's bug, but a node must not raise out of its message
handler because a peer sent a bad frame. The node rejects the frame with the
same ``hive.policy.denied`` shape used for every other refused message, and
stays up.
"""
import json
import unittest
from unittest.mock import MagicMock, patch

from ovos_bus_client.message import Message
from ovos_bus_client.session import Session

from hivemind_bus_client import HiveMessage, HiveMessageType
from hivemind_core.protocol import (HiveMindClientConnection,
                                    HiveMindListenerProtocol)

#: the shape a misbehaving peer sends: a bus Message dict, not a HiveMessage
BAD_PAYLOAD = {"type": "recognizer_loop:utterance",
               "data": {"utterances": ["hello"]},
               "context": {}}

WRAPPER_TYPES = [HiveMessageType.QUERY, HiveMessageType.BROADCAST,
                 HiveMessageType.PROPAGATE, HiveMessageType.ESCALATE,
                 HiveMessageType.CASCADE]


def _make_protocol():
    agent = MagicMock()
    agent.bus = MagicMock()
    agent.callbacks = MagicMock()

    db_user = MagicMock(api_key="test-key")
    db_user.allowed_types = ["recognizer_loop:utterance"]
    db_user.is_admin = True

    db = MagicMock()
    db.get_client_by_api_key.return_value = db_user
    db.refresh.return_value = db_user

    return HiveMindListenerProtocol(agent_protocol=agent, db=db)


def _make_client(protocol):
    client = HiveMindClientConnection(
        key="test-key",
        send_msg=MagicMock(),
        disconnect=MagicMock(),
        hm_protocol=protocol,
        sess=Session("a-session"),
    )
    client.name = "test-client"
    client.allowed_types = ["recognizer_loop:utterance"]
    # an established Noise session that hands the plaintext to send_msg
    client.noise_transport = MagicMock()
    client.noise_transport.send_message.side_effect = (
        lambda payload, raw_send, **_: raw_send(payload))
    return client


def _sent(client):
    return "".join(str(c.args[0]) for c in client.send_msg.call_args_list)


class TestMalformedWrapperPayload(unittest.TestCase):
    def test_malformed_query_is_rejected_not_crashed(self):
        protocol = _make_protocol()
        client = _make_client(protocol)
        message = HiveMessage(HiveMessageType.QUERY, payload=BAD_PAYLOAD)

        protocol.handle_message(message, client)  # must not raise

        sent = _sent(client)
        self.assertIn("hive.policy.denied", sent)
        self.assertIn("malformed_payload", sent)

    def test_every_wrapper_type_rejects_a_malformed_payload(self):
        for msg_type in WRAPPER_TYPES:
            with self.subTest(msg_type=msg_type):
                protocol = _make_protocol()
                client = _make_client(protocol)
                message = HiveMessage(msg_type, payload=BAD_PAYLOAD)

                protocol.handle_message(message, client)  # must not raise

                self.assertIn("malformed_payload", _sent(client))

    def test_a_malformed_frame_does_not_kick_the_peer(self):
        """A bad frame is a bug in the peer, not an illegal action — the
        connection stays up so the peer can be told about it."""
        protocol = _make_protocol()
        client = _make_client(protocol)

        protocol.handle_message(
            HiveMessage(HiveMessageType.QUERY, payload=BAD_PAYLOAD), client)

        client.disconnect.assert_not_called()

    def test_a_well_formed_query_is_untouched(self):
        protocol = _make_protocol()
        client = _make_client(protocol)
        bus_msg = Message("recognizer_loop:utterance", {"utterances": ["hi"]})
        message = HiveMessage(HiveMessageType.QUERY,
                              payload=HiveMessage(HiveMessageType.BUS, bus_msg))

        protocol.handle_message(message, client)

        self.assertNotIn("malformed_payload", _sent(client))
        protocol.agent_protocol.get_bus.assert_called()


#: Exact frames an authenticated peer can put on the websocket. Each one used
#: to escape ``handle_message`` uncaught. Keyed by what makes them malformed.
MALFORMED_FRAMES = {
    # the nested envelope is rebuilt, and ITS payload is dereferenced too:
    # one forced level was not enough
    "propagate/nested-bus-without-type":
        '{"msg_type":"propagate","payload":{"msg_type":"bus","payload":{}}}',
    "escalate/nested-bus-without-type":
        '{"msg_type":"escalate","payload":{"msg_type":"bus","payload":{}}}',
    "query/nested-bus-without-type":
        '{"msg_type":"query","payload":{"msg_type":"bus","payload":{}}}',
    "cascade/nested-bus-without-type":
        '{"msg_type":"cascade","payload":{"msg_type":"bus","payload":{}}}',
    "broadcast/nested-bus-without-type":
        '{"msg_type":"broadcast","payload":{"msg_type":"bus","payload":{}}}',
    # a bus Message dict nested two levels down
    "propagate/bus-message-dict-two-levels-down":
        '{"msg_type":"propagate","payload":{"msg_type":"propagate",'
        '"payload":{"type":"x","data":{},"context":{}}}}',
    # SHARED_BUS rebuilds a bus Message from payload["type"] as well
    "shared_bus/payload-without-type":
        '{"msg_type":"shared_bus","payload":{}}',
    # a payload that is not a dict crashes the debug log, before any handler
    "query/payload-is-a-list": '{"msg_type":"query","payload":[1,2]}',
    "query/payload-is-a-number": '{"msg_type":"query","payload":7}',
}


class TestMalformedFrameOnTheWire(unittest.TestCase):
    """The frames above, through the real ``decode()`` and
    ``handle_message()`` path a websocket peer reaches."""

    def _handle(self, raw: str):
        protocol = _make_protocol()
        client = _make_client(protocol)
        # a malformed frame arrives over an established v3 Noise session (the
        # only way any non-HELLO/HANDSHAKE frame reaches decode): the Noise
        # transport authenticates and decrypts it, then the payload guard runs
        client.noise_transport.decrypt_frame.return_value = raw
        message = client.decode(b"noise-frame")  # must not raise
        protocol.handle_message(message, client)  # must not raise
        return client

    def test_every_malformed_frame_is_denied_and_the_peer_stays(self):
        for label, raw in MALFORMED_FRAMES.items():
            with self.subTest(frame=label):
                client = self._handle(raw)
                sent = _sent(client)
                self.assertIn("hive.policy.denied", sent)
                self.assertIn("malformed_payload", sent)
                client.disconnect.assert_not_called()

    def test_a_well_formed_frame_still_gets_through(self):
        raw = ('{"msg_type":"query","payload":{"msg_type":"bus","payload":'
               '{"type":"recognizer_loop:utterance",'
               '"data":{"utterances":["hi"]},"context":{}}}}')
        client = self._handle(raw)
        self.assertNotIn("malformed_payload", _sent(client))

    def test_a_well_formed_shared_bus_frame_still_gets_through(self):
        raw = ('{"msg_type":"shared_bus","payload":'
               '{"type":"recognizer_loop:utterance",'
               '"data":{"utterances":["hi"]},"context":{}}}')
        client = self._handle(raw)
        self.assertNotIn("malformed_payload", _sent(client))


class TestNestedPayloadOfAWrongType(unittest.TestCase):
    """A type that is not rebuilt, such as PING, returns its payload as stored.
    Inside a wrapper it must be refused as it is without one."""

    def _receive(self, frame, protocol=None):
        protocol = protocol or _make_protocol()
        client = _make_client(protocol)
        other = _make_client(protocol)
        other.name = "other"
        protocol.clients = {client.peer: client, other.peer: other}
        client.noise_transport.decrypt_frame.return_value = json.dumps(frame)
        protocol.handle_message(client.decode(b"noise-frame"), client)
        return client, other

    def _assert_dropped(self, frame):
        client, other = self._receive(frame)
        self.assertIn("malformed_payload", _sent(client))
        client.disconnect.assert_not_called()
        other.send_msg.assert_not_called()

    def test_a_payload_that_is_not_an_object(self):
        for wrapper in WRAPPER_TYPES:
            for inner in ("ping", "rendezvous", "intercom"):
                for payload in ([1], [], 7, True):
                    nested = {"msg_type": inner, "payload": payload}
                    with self.subTest(wrapper=wrapper, nested=nested):
                        self._assert_dropped(
                            {"msg_type": wrapper, "payload": nested})

    def test_a_payload_two_levels_down(self):
        self._assert_dropped(
            {"msg_type": "propagate", "payload": {
                "msg_type": "escalate", "payload": {
                    "msg_type": "ping", "payload": [1]}}})

    def test_a_null_payload(self):
        """HIVEMIND-MSG-1 §4: null is not the empty object."""
        for wrapper in WRAPPER_TYPES:
            for inner in ("ping", "rendezvous", "hello", "intercom"):
                nested = {"msg_type": inner, "payload": None}
                with self.subTest(wrapper=wrapper, nested=nested):
                    self._assert_dropped({"msg_type": wrapper, "payload": nested})

    def test_an_envelope_field_of_a_wrong_type(self):
        wrong = [{"metadata": value} for value in (
                     5, True, "text", [1], {"query_id": [1]}, {"query_id": {"a": 1}},
                     {"originator_peer": [1]}, {"responder_peer": {"a": 1}})]
        wrong += [{"target_peers": value} for value in (5, True, "text", {"a": 1}, [[1]])]
        for wrapper in WRAPPER_TYPES:
            for field in wrong:
                nested = {"msg_type": "bus", "payload": BAD_PAYLOAD}
                with self.subTest(wrapper=wrapper, outer=field):
                    self._assert_dropped(
                        {"msg_type": wrapper, "payload": nested, **field})
                with self.subTest(wrapper=wrapper, nested=field):
                    self._assert_dropped(
                        {"msg_type": wrapper, "payload": {**nested, **field}})

    def test_null_envelope_fields_are_read_as_absent(self):
        client, _ = self._receive(
            {"msg_type": "query", "metadata": None, "target_peers": None,
             "payload": {"msg_type": "bus", "payload": BAD_PAYLOAD,
                         "metadata": None, "target_peers": None}})
        self.assertNotIn("malformed_payload", _sent(client))
        client.disconnect.assert_not_called()

    def test_a_ping_without_a_usable_id_is_ignored(self):
        """HIVEMIND-MSG-1 §4: no reply, no forward, and not a malformed message."""
        good = {"flood_id": "f1", "peer": "sat"}
        pings = [{}] + [{"flood_id": "f1"}, {"peer": "sat"}] + [
            {**good, field: value} for field in good
            for value in ([1], {"a": 1}, 5, 0, True, None, "")]
        for wrapper in WRAPPER_TYPES:
            for ping in pings:
                with self.subTest(wrapper=wrapper, ping=ping):
                    client, other = self._receive(
                        {"msg_type": wrapper, "payload": {
                            "msg_type": "ping", "payload": ping}})
                    client.send_msg.assert_not_called()
                    other.send_msg.assert_not_called()
                    client.disconnect.assert_not_called()
                    self.assertEqual(client._malformed_count, 0)

    def test_a_ping_with_no_wrapper_reaches_the_handler_of_a_subclass(self):
        protocol = _make_protocol()
        with patch.object(protocol, "handle_unknown_message") as handler:
            self._receive({"msg_type": "ping", "payload": {}}, protocol)
        handler.assert_called_once()

    def test_a_good_ping_is_forwarded(self):
        client, other = self._receive(
            {"msg_type": "propagate", "payload": {
                "msg_type": "ping", "payload": {
                    "flood_id": "f1", "peer": "sat", "site_id": "kitchen",
                    "timestamp": 1.0}}})
        self.assertNotIn("malformed_payload", _sent(client))
        client.disconnect.assert_not_called()
        self.assertIn("f1", _sent(other))

    def test_a_revoked_client_that_sends_only_malformed_messages_is_closed(self):
        protocol = _make_protocol()
        protocol.db.get_client_by_api_key.return_value.api_key = "revoked"
        protocol.db.get_client_by_api_key.return_value.client_id = 1
        client, _ = self._receive({"msg_type": "query", "payload": [1]}, protocol)
        client.disconnect.assert_called_once_with(1008, "invalid api key")
        self.assertEqual([r["reason"] for r in protocol.get_recent_rejections()],
                         ["client_revoked"])


class TestGuardRunsBeforeTheDebugLog(unittest.TestCase):
    """``handle_message`` logs the message before it dispatches it, and
    rendering a HiveMessage asserts the payload is a dict. The guard has to be
    above that line or a payload of ``7`` never reaches it."""

    def test_a_non_dict_payload_never_reaches_the_log(self):
        protocol = _make_protocol()
        client = _make_client(protocol)
        message = HiveMessage(HiveMessageType.QUERY, payload=7)

        protocol.handle_message(message, client)  # must not raise

        self.assertIn("malformed_payload", _sent(client))


if __name__ == "__main__":
    unittest.main()
