"""One component handles each message that a satellite sends for the agent (#513).

A binary plugin and a service on the agent bus can both know how to answer
``speak:b64_audio``. The node offers the message to the plugin first, and emits
it on the agent bus only when the plugin leaves it.
"""
from unittest import mock

import pytest
from hivemind_bus_client.message import HiveMessage, HiveMessageType
from hivemind_plugin_manager.protocols import BinaryDataHandlerProtocol
from hivescope.node import MasterNode, SatelliteNode
from ovos_bus_client.message import Message

REQUEST = "speak:b64_audio"
ANSWER = "speak:b64_audio.response"


class PluginWithoutTheMethod(BinaryDataHandlerProtocol):
    """A plugin that does not know ``handle_agent_message``."""


class Plugin(BinaryDataHandlerProtocol):
    """Takes and answers the messages of type ``REQUEST``."""

    def __init__(self, error=None, **kwargs):
        super().__init__(**kwargs)
        self.error = error
        self.offered = []

    def handle_agent_message(self, message, client):
        self.offered.append(message)
        if self.error is not None:
            raise self.error
        if message.msg_type != REQUEST:
            return False
        client.send(HiveMessage(HiveMessageType.BUS,
                                message.reply(ANSWER, {"by": "plugin"})))
        return True


@pytest.fixture
def master():
    node = MasterNode.create("M0")
    # an OVOS service on the agent bus that answers the same request
    bus = node.agent_protocol.bus
    bus.on(REQUEST, lambda m: bus.emit(m.reply(ANSWER, {"by": "bus service"})))
    node.hm_protocol.policy_chain.observe = mock.Mock(
        wraps=node.hm_protocol.policy_chain.observe)
    yield node
    node.cleanup()


@pytest.fixture
def satellite(master):
    node = SatelliteNode.create("kitchen")
    node.connect(master, allowed_types=[REQUEST, "recognizer_loop:utterance"])
    yield node
    node.disconnect()
    node.cleanup()


def _use(master, plugin):
    plugin.hm_protocol = master.hm_protocol
    master.hm_protocol.binary_data_protocol = plugin
    return plugin


def _answers(satellite):
    return [r.payload["data"]["by"] for r in satellite.recorder.snapshot()
            if r.direction == "in" and r.msg_type == HiveMessageType.BUS.value
            and r.payload["type"] == ANSWER]


def _on_the_bus(master, msg_type=REQUEST):
    return [m for m in master.agent_protocol.injected if m.msg_type == msg_type]


def _observed(master):
    return [c.args[0].msg_type
            for c in master.hm_protocol.policy_chain.observe.call_args_list]


def test_a_message_that_the_plugin_takes_has_one_answer(master, satellite):
    plugin = _use(master, Plugin())

    satellite.send(Message(REQUEST, {"utterance": "hi"}))

    assert _answers(satellite) == ["plugin"]
    assert _on_the_bus(master) == []
    assert _observed(master) == [REQUEST]
    offered, = plugin.offered
    connection = master.hm_protocol.clients[satellite.peer]
    assert offered.data == {"utterance": "hi"}
    assert offered.context["source"] == offered.context["peer"] == satellite.peer
    assert offered.context["destination"] == master.hm_protocol._agent_label
    assert offered.context["session"]["session_id"] == connection.layer1_session_id


def test_a_message_that_the_plugin_leaves_reaches_the_bus(master, satellite):
    plugin = _use(master, Plugin())

    satellite.send(Message("recognizer_loop:utterance", {"utterances": ["hi"]}))

    assert [m.msg_type for m in plugin.offered] == ["recognizer_loop:utterance"]
    assert len(_on_the_bus(master, "recognizer_loop:utterance")) == 1
    assert _observed(master) == ["recognizer_loop:utterance"]


@pytest.mark.parametrize("plugin", [
    PluginWithoutTheMethod(),
    Plugin(error=RuntimeError("the plugin failed")),
    # core catches this error type from the agent bus too
    Plugin(error=ConnectionError("no speech server")),
], ids=["no method", "error", "connection error"])
def test_the_bus_answers_when_the_plugin_does_not(master, satellite, plugin):
    _use(master, plugin)

    satellite.send(Message(REQUEST, {"utterance": "hi"}))

    assert _answers(satellite) == ["bus service"]
    assert _observed(master) == [REQUEST]


@pytest.mark.parametrize("result", [False, True, RuntimeError("the plugin failed")],
                         ids=["leaves", "takes", "error"])
def test_what_the_plugin_changes_stays_in_the_plugin(master, satellite, result):
    connection = master.hm_protocol.clients[satellite.peer]
    changed = []

    class ChangingPlugin(BinaryDataHandlerProtocol):
        def handle_agent_message(self, message, client):
            message.data["utterance"] = "other text"
            message.context["source"] = message.context["peer"] = "victim::x"
            message.context["session"]["session_id"] = "default"
            changed.append(message)
            if isinstance(result, Exception):
                raise result
            return result

    _use(master, ChangingPlugin())

    satellite.send(Message(REQUEST, {"utterance": "hi"}))

    assert len(changed) == 1
    observed, = [c.args[0] for c in master.hm_protocol.policy_chain.observe.call_args_list]
    emitted = _on_the_bus(master)
    assert len(emitted) == (0 if result is True else 1)
    for message in [observed, *emitted]:
        assert message.data == {"utterance": "hi"}
        assert message.context["source"] == message.context["peer"] == satellite.peer
        assert message.context["session"]["session_id"] == connection.layer1_session_id


@pytest.mark.filterwarnings("ignore:coroutine .* was never awaited")
def test_an_async_method_does_not_take_the_message(master, satellite):
    class AsyncPlugin(BinaryDataHandlerProtocol):
        async def handle_agent_message(self, message, client):
            return True

    _use(master, AsyncPlugin())

    satellite.send(Message(REQUEST, {"utterance": "hi"}))

    assert _answers(satellite) == ["bus service"]


def test_a_denied_message_is_never_offered(master, satellite):
    plugin = _use(master, Plugin())

    satellite.send(Message("speak:synth", {"utterance": "hi"}))

    assert plugin.offered == []
    assert _observed(master) == []


def test_a_message_of_a_revoked_client_is_never_offered(master, satellite):
    plugin = _use(master, Plugin())
    connection = master.hm_protocol.clients[satellite.peer]

    with mock.patch.object(master.hm_protocol, "_close_if_revoked",
                           return_value=True):
        master.hm_protocol.handle_inject_agent_msg(
            Message(REQUEST, {"utterance": "hi"}), connection)

    assert plugin.offered == []
    assert _answers(satellite) == []


def test_the_plugin_answers_while_the_agent_bus_is_down(master, satellite):
    _use(master, Plugin())

    with mock.patch.object(master.agent_protocol, "get_bus",
                           side_effect=ConnectionError("no OVOS messagebus")):
        satellite.send(Message(REQUEST, {"utterance": "hi"}))

    assert _answers(satellite) == ["plugin"]
    assert _observed(master) == [REQUEST]
