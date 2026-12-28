"""A replacement Message of a ``Mutation`` reaches the backend.

HIVEMIND-POLICY-1 §3: a mutation is applied to the message before the policies
after it *and the backend* see it.
"""
from copy import deepcopy
from unittest.mock import MagicMock

import pytest
from hivemind_plugin_manager import Mutation, PolicyPlugin, Verdict
from ovos_bus_client.message import Message
from ovos_bus_client.session import Session

from hivemind_core.policy import PolicyChain
from hivemind_core.protocol import (HiveMindClientConnection,
                                    HiveMindListenerProtocol)

UTTERANCE = "recognizer_loop:utterance"


class Replace(Mutation):
    def __init__(self, make):
        self.make = make

    def apply(self, message, client):
        return self.make(message)


class Tag(Mutation):
    def apply(self, message, client):
        message.data["tag"] = True


class Policy(PolicyPlugin):
    """Returns a fixed verdict and records what the chain gives it."""

    def __init__(self, verdict):
        super().__init__()
        self.verdict = verdict
        self.reviewed, self.observed = [], []

    def review(self, message, client):
        self.reviewed.append(message.msg_type)
        return self.verdict

    def observe(self, message, client):
        self.observed.append((message.msg_type, dict(message.data)))


def _other(message):
    return Message("other", {"utterances": ["safe text"], "lang": "pt-PT"},
                   {"note": "from the policy"})


class BlockForClient(PolicyPlugin):
    """Writes a restriction of the client into the session, as the OVOS policy does."""

    def review(self, message, client):
        class Block(Mutation):
            def apply(self, message, client):
                session = message.context.setdefault("session", {})
                session.setdefault("blacklisted_intents", []).append(client.name)

        return Verdict.allow(Block())


@pytest.fixture
def node():
    agent = MagicMock()
    agent.get_bus.return_value = agent.bus
    agent.plugin_id = "agent"
    row = MagicMock(api_key="test-key", is_admin=False, allowed_types=[UTTERANCE])
    db = MagicMock()
    db.get_client_by_api_key.return_value = row
    protocol = HiveMindListenerProtocol(agent_protocol=agent, db=db)
    client = HiveMindClientConnection(
        key="test-key", send_msg=MagicMock(), disconnect=MagicMock(),
        hm_protocol=protocol, sess=Session(session_id="mine"))
    client.name = "test-client"
    client.allowed_types = [UTTERANCE]
    client.send = MagicMock()
    return protocol, client


def _utterance():
    return Message(UTTERANCE, {"utterances": ["original"]},
                   {"session": {"session_id": "mine"}})


def test_the_agent_bus_gets_the_replacement_and_what_came_after_it(node):
    protocol, client = node
    policy = Policy(Verdict.allow(Replace(_other), Tag()))
    protocol.policy_chain = PolicyChain(policies=[policy])

    protocol.handle_inject_agent_msg(_utterance(), client)

    emitted = protocol.agent_protocol.bus.emit.call_args[0][0]
    assert emitted.msg_type == "other"
    assert emitted.data == {"utterances": ["safe text"], "lang": "pt-PT", "tag": True}
    assert emitted.context["note"] == "from the policy"
    # the node still writes its own keys after the chain
    assert emitted.context["source"] == emitted.context["peer"] == client.peer
    assert emitted.context["destination"] == "agent"
    assert emitted.context["session"]["session_id"] == f"{client.session_namespace}:mine"
    assert policy.observed == [("other", emitted.data)]


def test_the_answer_to_a_query_uses_the_replacement(node):
    protocol, client = node
    protocol.policy_chain = PolicyChain(policies=[Policy(Verdict.allow(Replace(_other)))])

    admitted = protocol._admit_for_query(_utterance(), client)

    assert admitted.data == {"utterances": ["safe text"], "lang": "pt-PT"}


def test_clients_do_not_share_a_constant_replacement(node):
    protocol, first = node
    second = HiveMindClientConnection(
        key="test-key", send_msg=MagicMock(), disconnect=MagicMock(),
        hm_protocol=protocol, sess=Session(session_id="other"))
    second.name = "second-client"
    second.allowed_types = [UTTERANCE]
    constant = Message("other", {"n": {}}, {"session": {}})
    protocol.policy_chain = PolicyChain(policies=[
        Policy(Verdict.allow(Replace(lambda message: constant), Tag())), BlockForClient()])
    emit = protocol.agent_protocol.bus.emit

    protocol.handle_inject_agent_msg(_utterance(), first)
    sent = emit.call_args[0][0]
    query = protocol._admit_for_query(_utterance(), first)
    before = [deepcopy((m.data, m.context)) for m in (sent, query)]
    protocol.handle_inject_agent_msg(_utterance(), second)

    assert [(m.data, m.context) for m in (sent, query)] == before
    assert sent.context["source"] == query.context["source"] == first.peer
    last = emit.call_args[0][0]
    assert last.context["source"] == second.peer != first.peer
    assert last.context["session"]["blacklisted_intents"] == ["second-client"]
    assert (constant.data, constant.context) == ({"n": {}}, {"session": {}})


def test_a_later_deny_names_the_type_that_the_client_sent(node):
    protocol, client = node
    later = Policy(Verdict.deny("not_now"))
    protocol.policy_chain = PolicyChain(
        policies=[Policy(Verdict.allow(Replace(_other))), later])

    protocol.handle_inject_agent_msg(_utterance(), client)

    protocol.agent_protocol.bus.emit.assert_not_called()
    assert later.reviewed == ["other"]
    assert client.send.call_args[0][0].payload.data["denied_type"] == UTTERANCE


def test_a_replacement_that_is_not_a_message_is_a_deny(node):
    protocol, client = node
    protocol.policy_chain = PolicyChain(
        policies=[Policy(Verdict.allow(Replace(lambda message: {"type": "other"})))])

    protocol.handle_inject_agent_msg(_utterance(), client)

    protocol.agent_protocol.bus.emit.assert_not_called()
    denied = client.send.call_args[0][0].payload.data
    assert denied["code"] == "policy_error"
    assert denied["data"]["mutation"] == "Replace"
