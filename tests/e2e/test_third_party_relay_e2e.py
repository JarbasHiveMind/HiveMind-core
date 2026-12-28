"""A server relays the ``3rdparty`` messages of an application.

The payload belongs to the application. The server forwards it under the
permission of the routing type that carries it, and does not read it.
"""
import pytest

pytest.importorskip("hivescope")

from hivemind_bus_client.message import HiveMessage, HiveMessageType  # noqa: E402
from hivescope import Link, TopologyBuilder  # noqa: E402

THIRD_PARTY = {"msg_type": "3rdparty", "payload": {"app": "chess", "move": "e4"}}


@pytest.fixture
def hive():
    """Return a function that starts a server with two satellites."""
    topology = TopologyBuilder()

    def start(**permissions):
        master = topology.add_master("M0")
        first = topology.add_satellite("S0", master, link=Link(), **permissions)
        second = topology.add_satellite("S1", master, link=Link())
        topology.start_all()
        return master, first, second

    yield start
    topology.stop_all()


def _third_party_payloads(satellite):
    return [record.payload["payload"]
            for record in satellite.recorder.received("propagate", direction="in")
            if record.payload["msg_type"] == "3rdparty"]


@pytest.mark.xfail(strict=True, raises=AssertionError,
                   reason="HiveMind-core#499")
def test_a_propagated_third_party_message_reaches_the_other_satellite(hive):
    master, first, second = hive()
    master.agent_protocol.clear()

    first.send(HiveMessage(HiveMessageType.PROPAGATE, THIRD_PARTY))

    assert _third_party_payloads(second) == [THIRD_PARTY["payload"]]
    assert _third_party_payloads(first) == []
    assert first.link.connection.closes["client"] is None
    assert master.agent_protocol.injected == []


@pytest.mark.xfail(strict=True, raises=AssertionError,
                   reason="HiveMind-core#499")
def test_a_satellite_without_the_propagate_permission_is_disconnected(hive):
    master, first, second = hive(can_propagate=False)

    first.send(HiveMessage(HiveMessageType.PROPAGATE, THIRD_PARTY))

    assert _third_party_payloads(second) == []
    close = first.link.connection.closes["client"]
    assert close is not None and close.code == 4003
