"""A lifecycle event names the connection, not only the client.

``key`` is the access key: it names a CLIENT row, and it is not a secret —
``list-clients`` prints it and the admin panel shows it. What it cannot do is
tell two connections apart, because two satellites may hold the same access
key. ``peer`` is unique per connection.

Both are on the payload. Removing ``key`` would break a consumer that reads
the documented field for no gain; carrying only ``key`` leaves two
disconnects on one shared key indistinguishable. ``peer`` does not pair a
disconnect with its connect: the connect fires before HELLO, and HELLO
replaces the session the peer string is built from.
"""
import unittest
from unittest.mock import MagicMock, patch

from hivemind_core.protocol import (HiveMindClientConnection,
                                    HiveMindListenerProtocol)

SHARED_KEY = "one-key-two-satellites"


def _protocol():
    agent = MagicMock()
    agent.bus = MagicMock()
    agent.callbacks = MagicMock()
    return HiveMindListenerProtocol(agent_protocol=agent, db=MagicMock())


def _client(proto, peer):
    client = HiveMindClientConnection(
        key=SHARED_KEY, send_msg=MagicMock(), disconnect=MagicMock(),
        hm_protocol=proto)
    client.name = peer
    client.reported = True  # the handshake is complete
    return client


class TestLifecyclePayloads(unittest.TestCase):

    def _emitted(self, proto, fn, client):
        sent = []
        with patch.object(proto, "_emit_lifecycle",
                          side_effect=lambda c, m: sent.append(m)):
            fn(client)
        return sent

    def test_disconnect_carries_both_identifiers(self):
        proto = _protocol()
        client = _client(proto, "sat-a::1::kitchen::s1")
        sent = self._emitted(proto, proto.handle_client_disconnected, client)
        self.assertTrue(sent, "no lifecycle message was emitted")
        data = sent[0].data
        self.assertEqual(data.get("key"), SHARED_KEY)
        self.assertEqual(data.get("peer"), client.peer)

    def test_two_connections_on_one_key_are_distinguishable(self):
        """The whole point: same key, different peer."""
        proto = _protocol()
        a = _client(proto, "sat-a::1::kitchen::s1")
        b = _client(proto, "sat-b::1::kitchen::s2")

        first = self._emitted(proto, proto.handle_client_disconnected, a)[0].data
        second = self._emitted(proto, proto.handle_client_disconnected, b)[0].data

        self.assertEqual(first["key"], second["key"])
        self.assertNotEqual(first["peer"], second["peer"],
                            "two connections sharing a key are indistinguishable")

    def test_the_documented_key_field_is_not_removed(self):
        """`key` is documented in docs/protocol.md; consumers read it."""
        proto = _protocol()
        client = _client(proto, "sat-a::1::kitchen::s1")
        data = self._emitted(proto, proto.handle_client_disconnected, client)[0].data
        self.assertIn("key", data)


class TestReportsComeInPairs(unittest.TestCase):
    """A plugin that counts connections needs one disconnect for each connect."""

    def _reports(self, proto):
        reports = []
        for owner, callbacks in (("owner", proto.callbacks),
                                 ("binary", proto.binary_data_protocol.callbacks),
                                 ("agent", proto.agent_protocol.callbacks)):
            for name in ("on_connect", "on_disconnect"):
                setattr(callbacks, name,
                        lambda _, report=f"{owner} {name}": reports.append(report))
        proto._emit_lifecycle = lambda _, message: reports.append(message.msg_type)
        return reports

    def test_a_disconnect_that_the_transport_repeats_is_reported_once(self):
        """The HTTP transport reports the disconnect, and its ``disconnect``
        reports it again while the client is still registered."""
        proto = _protocol()
        reports = self._reports(proto)
        client = _client(proto, "sat-a::1::kitchen")
        registered = [client]

        def disconnect(*_):
            if registered:
                proto.handle_client_disconnected(registered.pop())

        client.disconnect = disconnect
        proto.handle_client_disconnected(client)
        self.assertEqual(registered, [])
        self.assertEqual(sorted(reports), [
            "agent on_disconnect", "binary on_disconnect",
            "hive.client.disconnect", "owner on_disconnect"])

    def test_a_connection_that_closed_during_its_handshake_is_not_reported(self):
        """The MQTT transport closes idle connections from another thread."""
        proto = _protocol()
        reports = self._reports(proto)
        client = _client(proto, "sat-a::1::kitchen")
        client.reported = False
        client.noise_handshake = MagicMock()

        def split(_):
            proto.handle_client_disconnected(client)
            return MagicMock(remote_static_key=None)

        with patch("hivemind_core.protocol.NoiseTransport", side_effect=split), \
                patch.object(proto, "_get_pinned_client_noise_key",
                             return_value=None):
            proto._finish_noise_handshake(client)
        self.assertEqual(reports, [])


if __name__ == "__main__":
    unittest.main()
