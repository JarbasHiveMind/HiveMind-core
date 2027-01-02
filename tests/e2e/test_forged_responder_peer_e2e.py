"""A client answers a CASCADE in the name of hivemind-core."""
import pytest
from hivemind_bus_client.message import HiveMessage, HiveMessageType
from hivescope import Link, TopologyBuilder
from ovos_bus_client.message import Message


def _answer_as(responder):
    """Another client answers as ``responder``. Return the names on the answers that the asker gets."""
    topology = TopologyBuilder()
    master = topology.add_master("M0")
    asker = topology.add_satellite("asker", master, link=Link(), allowed_types=["question"])
    other = topology.add_satellite("other", master, link=Link(), allowed_types=[])
    topology.start_all()
    names = []
    asker.shim.on(HiveMessageType.CASCADE, lambda m: names.append(m.metadata["responder_peer"]))
    try:
        asker.send(HiveMessage(HiveMessageType.CASCADE,
                               HiveMessage(HiveMessageType.BUS, Message("question")),
                               metadata={"query_id": "q1"}))
        request = other.recorder.received(HiveMessageType.CASCADE.value, direction="in")
        assert len(request) == 1  # hivemind-core gives the request, with its query_id, to each client
        name = master.identity.public_key if responder == "server" else responder
        other.send(HiveMessage(HiveMessageType.CASCADE,
                               HiveMessage(HiveMessageType.BUS, Message("any.message")),
                               metadata={"query_id": "q1", "is_response": True,
                                         "originator_peer": asker.peer, "responder_peer": name}))
        return ["server" if n == master.identity.public_key else n for n in names]
    finally:
        topology.stop_all()


def test_an_answer_with_another_name_reaches_the_asker():
    assert _answer_as("other-node") == ["other-node"]


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="HiveMind-core#505")
def test_a_client_cannot_answer_in_the_name_of_the_server():
    assert "server" not in _answer_as("server")
