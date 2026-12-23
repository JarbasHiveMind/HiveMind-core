"""The pipeline that a satellite declares in its HELLO is part of its session.

A real client sends its session once, in the HELLO. Its later messages carry
only ``session_id`` and ``site_id``. The server keeps the declared pipeline for
those messages, as it keeps the language and the location.

Both ends run in one process and share one OVOS configuration. The satellites
connect while it holds ``OWN_PIPELINE``, so their client declares that one. Then
it changes to ``SERVER_PIPELINE``, so a pipeline that the server fills in is
never equal to a declared one.
"""
import os
import time

import pytest
from hivemind_bus_client.client import HiveMessageBusClient
from hivemind_bus_client.identity import NodeIdentity
from hivemind_bus_client.message import HiveMessage, HiveMessageType
from json_database import JsonStorage
from ovos_bus_client.message import Message
from ovos_config.config import Configuration

from hivescope import Link, TopologyBuilder
from hivescope.assertions import assert_destination_routed

UTTERANCE = "recognizer_loop:utterance"
ALLOWED = [UTTERANCE, "speak"]
SERVER_PIPELINE = ["pipeline-of-the-server"]
OWN_PIPELINE = ["ovos-padatious-pipeline-plugin-high",
                "ovos-fallback-pipeline-plugin-low"]


def _wait_for(condition, timeout: float = 15.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


def _configure_pipeline(pipeline):
    configuration = Configuration()
    configuration["intents"] = {**configuration["intents"], "pipeline": pipeline}


@pytest.fixture
def satellites():
    """A server and two satellites, each on a link of its own."""
    shipped = Configuration()["intents"]["pipeline"]
    topology = TopologyBuilder()
    master = topology.add_master("M0")
    first = topology.add_satellite("S0", master, link=Link(), allowed_types=ALLOWED)
    second = topology.add_satellite("S1", master, link=Link(), allowed_types=ALLOWED)
    try:
        _configure_pipeline(OWN_PIPELINE)
        topology.start_all()
        _configure_pipeline(SERVER_PIPELINE)
        yield master, first, second
    finally:
        _configure_pipeline(shipped)
        topology.stop_all()


def _hello(satellite, **fields):
    """Say HELLO again with a session that has only these fields."""
    satellite.send(HiveMessage(HiveMessageType.HELLO, {
        "session": {"session_id": satellite.shim.session_id, **fields}}))


def _ask(master, satellite, **fields):
    """Send an utterance with the session that a real client puts on it, and
    return the message that reached the OVOS bus."""
    master.agent_protocol.injected.clear()
    satellite.send(Message(UTTERANCE, {"utterances": ["hello"]}, {
        "session": {"session_id": satellite.shim.session_id,
                    "site_id": satellite.identity.site_id, **fields}}))
    arrived = master.agent_protocol.last_injected(UTTERANCE)
    assert arrived is not None
    assert arrived.context["source"] == satellite.peer
    return arrived


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="HiveMind-core#488")
def test_the_pipeline_of_the_hello_reaches_ovos(satellites):
    master, first, second = satellites
    _hello(second)

    assert "pipeline" not in _ask(master, second).context["session"]
    arrived = _ask(master, first)
    assert arrived.context["session"].get("pipeline") == OWN_PIPELINE

    master.emit_on_bus(arrived.reply("speak", {"utterance": "only for S0"}))
    assert_destination_routed(master, first, other_satellites=[second],
                              msg_type=HiveMessageType.BUS.value)


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="HiveMind-core#488")
def test_a_client_on_a_websocket_keeps_its_pipeline(tmp_path):
    shipped = Configuration()["intents"]["pipeline"]
    topology = TopologyBuilder()
    master = topology.add_master("M0", use_loopback=True)
    master.register_satellite("kitchen-key", password="kitchen-password",
                              allowed_types=ALLOWED)
    topology.start_all()
    host, port = master.network_protocol.url.rstrip("/").rsplit(":", 1)
    identity = NodeIdentity(
        identity_file=JsonStorage(os.path.join(tmp_path, "kitchen.json")))
    identity.name = "kitchen"
    client = HiveMessageBusClient(
        key="kitchen-key", password="kitchen-password", host=host,
        port=int(port), useragent="kitchen", self_signed=False,
        identity=identity)
    try:
        _configure_pipeline(OWN_PIPELINE)
        client.connect(site_id="kitchen")
        client.wait_for_handshake(timeout=15)
        assert _wait_for(lambda: master.hm_protocol.clients)
        _configure_pipeline(SERVER_PIPELINE)

        client.emit(Message(UTTERANCE, {"utterances": ["hello"]}))

        assert _wait_for(lambda: master.agent_protocol.last_injected(UTTERANCE))
        arrived = master.agent_protocol.last_injected(UTTERANCE)
        assert arrived.context["session"].get("pipeline") == OWN_PIPELINE
    finally:
        client.close()
        _configure_pipeline(shipped)
        topology.stop_all()


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="HiveMind-core#488")
def test_a_satellite_that_returns_keeps_its_pipeline(satellites):
    master, first, _ = satellites
    _hello(first, pipeline=["pipeline-of-the-first-connection"])
    _ask(master, first)
    first.disconnect()
    _configure_pipeline(OWN_PIPELINE)
    first.connect(master, link=first.link, register=False)
    _configure_pipeline(SERVER_PIPELINE)

    assert _ask(master, first).context["session"].get("pipeline") == OWN_PIPELINE


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="HiveMind-core#488")
@pytest.mark.parametrize("absent", [None, []])
def test_an_absent_pipeline_of_a_message_keeps_the_one_of_the_hello(satellites, absent):
    master, first, _ = satellites

    arrived = _ask(master, first, pipeline=absent)

    assert arrived.context["session"].get("pipeline") == OWN_PIPELINE


def test_the_pipeline_of_a_message_wins(satellites):
    master, first, _ = satellites

    arrived = _ask(master, first, pipeline=["pipeline-of-the-message"])

    assert arrived.context["session"]["pipeline"] == ["pipeline-of-the-message"]


@pytest.mark.parametrize("fields", [{}, {"pipeline": None}, {"pipeline": []},
                                    {"pipeline": "not-a-list"}, {"pipeline": [1]}])
def test_a_hello_without_a_pipeline_gets_none(satellites, fields):
    """The server never fills in a pipeline, and forgets the one of an earlier HELLO."""
    master, first, _ = satellites
    _hello(first, **fields)

    assert "pipeline" not in _ask(master, first).context["session"]
