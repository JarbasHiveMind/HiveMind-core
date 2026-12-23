"""One live connection of a client holds its durable identity (HIVEMIND-BRIDGE-1 §4).

A satellite that comes back resumes its session: the same peer id and the same
Layer-1 session. When the old connection still looks open, the node asks it for
a sign of life, and replaces it when it is silent. When it answers, the second
connection gets a private identity.

``Question`` stands in for the transport: it keeps the question that the node
asked, and the test gives the answer. No test waits for the time limit.
"""
from unittest import mock

import pytest
from hivemind_bus_client.message import HiveMessage, HiveMessageType
from hivemind_bus_client.noise import MAX_REASSEMBLY_BYTES
from hivescope import node as hivescope_node
from hivescope.node import MasterNode, SatelliteNode
from ovos_bus_client.message import Message

UTTERANCE = "recognizer_loop:utterance"


class Question:
    """The ``ask_alive`` of a transport. Keeps each question until answered."""

    def __init__(self, connection):
        self.timeouts = []
        self._answers = []
        connection.ask_alive = self

    def __call__(self, timeout, answer):
        self.timeouts.append(timeout)
        self._answers.append(answer)

    def answer(self, alive):
        self._answers.pop(0)(alive)


@pytest.fixture
def master():
    node = MasterNode.create("M0")
    yield node
    node.cleanup()


@pytest.fixture
def satellites(master):
    """Factory of connections of ONE client: one access key, one identity file,
    one session name."""
    made = []

    def connect():
        if made:
            with mock.patch.object(hivescope_node, "make_identity",
                                   return_value=made[0].identity):
                satellite = SatelliteNode.create("kitchen-pi")
            satellite.shim._session_id = made[0].shim.session_id
            satellite._master = master
            hivescope_node._deliver(
                lambda: master.network_protocol.connect_satellite(satellite))
        else:
            satellite = SatelliteNode.create("kitchen-pi")
            satellite.shim._session_id = "kitchen"
            satellite.connect(master, allowed_types=[UTTERANCE])
        made.append(satellite)
        return satellite

    yield connect
    for satellite in made:
        satellite.disconnect()
        satellite.cleanup()


def _ask(satellite, text, session="kitchen"):
    satellite.send(Message(UTTERANCE, {"utterances": [text]},
                           {"session": {"session_id": session}}))


def _request(master, text):
    """The request as a skill sees it on the agent bus."""
    found, = [m for m in master.agent_protocol.injected
              if m.msg_type == UTTERANCE and m.data["utterances"] == [text]]
    return found


def _utterances(master):
    return [m.data["utterances"][0] for m in master.agent_protocol.injected
            if m.msg_type == UTTERANCE]


def _reply(master, request, text):
    master.emit_on_bus(request.reply("speak", {"utterance": text}))


def _heard(satellite):
    return [(r.payload["data"]["utterance"],
             r.payload["context"]["session"]["session_id"])
            for r in satellite.recorder.snapshot()
            if r.direction == "in" and r.msg_type == HiveMessageType.BUS.value
            and r.payload["type"] == "speak"]


def _layer1(request):
    return request.context["session"]["session_id"]


def _lifecycle(master, name):
    return [m for m in master.agent_protocol.injected if m.msg_type == name]


def test_a_satellite_that_closed_and_came_back_resumes(master, satellites):
    a = satellites()
    _ask(a, "before")
    peer = a.peer
    a.disconnect()

    b = satellites()
    _ask(b, "after")
    _reply(master, _request(master, "before"), "timer")

    assert b.peer == peer
    assert _layer1(_request(master, "after")) == _layer1(_request(master, "before"))
    assert _heard(b) == [("timer", "kitchen")]


def test_a_silent_connection_is_replaced(master, satellites):
    a = satellites()
    peer, dead = a.peer, a._connection
    question = Question(dead)
    _ask(a, "before")

    b = satellites()
    assert question.timeouts == [master.hm_protocol.liveness_timeout] == [3.0]
    question.answer(False)
    _ask(b, "after")
    _reply(master, _request(master, "before"), "pending answer")

    assert b.peer == peer
    assert _layer1(_request(master, "after")) == _layer1(_request(master, "before"))
    assert _heard(b) == [("pending answer", "kitchen")]
    assert _heard(a) == []
    assert [m.data["peer"] for m in _lifecycle(master, "hive.client.disconnect")] == [peer]


def test_the_late_close_of_a_replaced_connection_changes_nothing(master, satellites):
    a = satellites()
    peer, dead = a.peer, a._connection
    question = Question(dead)
    _ask(a, "before")
    b = satellites()
    question.answer(False)

    # the transport reports the close of the dead socket seconds later
    master.hm_protocol.handle_client_disconnected(dead)

    assert master.hm_protocol.clients == {peer: b._connection}
    assert len(_lifecycle(master, "hive.client.disconnect")) == 1
    _reply(master, _request(master, "before"), "timer")
    assert _heard(b) == [("timer", "kitchen")]


def test_frames_a_replaced_connection_had_buffered_are_dropped(master, satellites):
    a = satellites()
    dead = a._connection
    question = Question(dead)
    satellites()
    question.answer(False)

    master.hm_protocol.handle_message(
        HiveMessage(HiveMessageType.BUS, Message(UTTERANCE, {"utterances": ["stale"]})),
        dead)

    assert _utterances(master) == []


def test_two_live_connections_have_separate_sessions(master, satellites):
    a = satellites()
    question = Question(a._connection)
    b = satellites()
    question.answer(True)
    _ask(a, "from a")
    _ask(b, "from b")
    from_a, from_b = _request(master, "from a"), _request(master, "from b")

    assert a.peer != b.peer
    assert _layer1(from_a) != _layer1(from_b)
    assert from_a.context["source"] != from_b.context["source"]

    _reply(master, from_a, "for a")
    _reply(master, from_b, "for b")
    assert _heard(a) == [("for a", "kitchen")]
    assert _heard(b) == [("for b", "kitchen")]


def test_a_private_session_never_gets_the_late_replies_of_the_durable_one(
        master, satellites):
    a = satellites()
    question = Question(a._connection)
    b = satellites()
    question.answer(True)
    _ask(a, "from a")
    a.disconnect()
    # a new HELLO does not promote a private connection to the free place
    master.hm_protocol.handle_message(
        HiveMessage(HiveMessageType.HELLO, {"session": {"session_id": "kitchen"}}),
        b._connection)

    _reply(master, _request(master, "from a"), "late")

    assert _heard(b) == []


def test_the_durable_session_never_gets_the_late_replies_of_a_private_one(
        master, satellites):
    a = satellites()
    question = Question(a._connection)
    b = satellites()
    question.answer(True)
    _ask(b, "from b")
    b.disconnect()

    _reply(master, _request(master, "from b"), "late")

    assert _heard(a) == []


def test_messages_wait_in_order_and_other_clients_do_not(master, satellites):
    a = satellites()
    question = Question(a._connection)
    b = satellites()
    other = SatelliteNode.create("other")
    other.connect(master, allowed_types=[UTTERANCE])
    try:
        _ask(b, "one")
        _ask(b, "two")
        _ask(other, "other")
        _ask(a, "holder")
        assert _utterances(master) == ["other", "holder"]

        question.answer(False)
        _ask(b, "three")
        assert _utterances(master) == ["other", "holder", "one", "two", "three"]
    finally:
        other.disconnect()
        other.cleanup()


@pytest.mark.parametrize("alive", [True, False])
def test_a_waiting_message_that_fails_closes_its_own_connection(
        master, satellites, alive):
    """The answer runs on the holder's side of the transport, so an error that
    leaves it would close the healthy holder."""
    a = satellites()
    question = Question(a._connection)
    b = satellites()
    waiting = b._connection
    waiting.disconnect = mock.Mock(wraps=waiting.disconnect)
    failing = HiveMessage(HiveMessageType.BUS,
                          Message(UTTERANCE, {"utterances": ["fails"]}),
                          route="not a list")
    master.hm_protocol.handle_message(failing, waiting)
    _ask(b, "after the error")

    question.answer(alive)

    assert waiting.disconnect.call_args_list[0].args[0] == 1011
    assert _utterances(master) == []
    assert waiting._waiting is None
    assert master.hm_protocol.recent_rejections[-1]["reason"] == "internal_error"
    if alive:
        _ask(a, "holder")
        assert _utterances(master) == ["holder"]


@pytest.mark.parametrize("oversized", ["utterance", "binary", "metadata"])
def test_a_connection_that_sends_too_much_while_it_waits_is_closed(
        master, satellites, oversized):
    a = satellites()
    question = Question(a._connection)
    b = satellites()
    waiting, codes = b._connection, []
    # a websocket reports its close later, and reads what it buffered before
    waiting.disconnect = lambda code=1000, reason="": codes.append(code)
    master.hm_protocol.max_waiting_bytes = 3000

    _ask(b, "x" * 1000)
    assert codes == []
    if oversized == "binary":
        b.send(HiveMessage(HiveMessageType.BINARY, bytes(3000)))
    elif oversized == "metadata":
        b.send(HiveMessage(HiveMessageType.BINARY, b"1",
                           metadata={"text": "x" * 3000}))
    else:
        _ask(b, "x" * 1000)
        _ask(b, "x" * 1000)

    assert codes[0] == 1009
    _ask(b, "late")
    question.answer(False)
    assert list(master.hm_protocol.clients) == [a.peer]
    assert _utterances(master) == []


def test_one_message_of_the_maximum_size_can_wait(master, satellites):
    assert master.hm_protocol.max_waiting_bytes == MAX_REASSEMBLY_BYTES


def test_the_new_connection_closes_while_it_waits(master, satellites):
    a = satellites()
    question = Question(a._connection)
    b = satellites()
    _ask(b, "never sent on")
    b.disconnect()

    question.answer(False)

    assert list(master.hm_protocol.clients) == [a.peer]
    assert _utterances(master) == []


def test_the_old_connection_closes_by_itself_during_the_question(master, satellites):
    a = satellites()
    peer = a.peer
    question = Question(a._connection)
    b = satellites()
    a.disconnect()
    question.answer(False)

    assert b.peer == peer
    assert list(master.hm_protocol.clients) == [peer]
    assert len(_lifecycle(master, "hive.client.disconnect")) == 1


def test_two_connections_arrive_during_one_question(master, satellites):
    a = satellites()
    peer = a.peer
    first_question = Question(a._connection)
    b, c = satellites(), satellites()
    second_question = Question(b._connection)
    first_question.answer(False)
    assert b.peer == peer
    first_question.answer(False)
    # C waited for A; the place now belongs to B, so B is asked
    second_question.answer(True)
    _ask(b, "from b")
    _ask(c, "from c")

    assert set(master.hm_protocol.clients) == {b.peer, c.peer}
    assert c.peer != peer
    assert _layer1(_request(master, "from b")) != _layer1(_request(master, "from c"))


def test_a_transport_that_cannot_ask_counts_as_alive(master, satellites):
    a = satellites()
    peer = a.peer
    assert a._connection.ask_alive is None
    b = satellites()

    assert a.peer == peer
    assert set(master.hm_protocol.clients) == {peer, b.peer}
    assert a._connection.session_namespace != b._connection.session_namespace


def test_an_access_key_alone_asks_nothing_and_resumes_nothing(master, satellites):
    """A HELLO in the clear is legal, and it proves no key."""
    a = satellites()
    peer = a.peer
    question = Question(a._connection)
    _ask(a, "before")
    connection_type = type(a._connection)

    def hello_with_the_access_key():
        connection = connection_type(
            key=a.identity.access_key, name=a.identity.name,
            send_msg=mock.Mock(), disconnect=mock.Mock(),
            hm_protocol=master.hm_protocol)
        master.hm_protocol.handle_message(
            HiveMessage(HiveMessageType.HELLO, {"session": {"session_id": "kitchen"}}),
            connection)
        return connection

    while_connected = hello_with_the_access_key()
    assert question.timeouts == []
    assert master.hm_protocol.clients[peer] is a._connection

    a.disconnect()
    while_away = hello_with_the_access_key()
    _reply(master, _request(master, "before"), "for the satellite only")
    for connection in (while_connected, while_away):
        assert connection.peer != peer
        connection.send_msg.assert_not_called()


def test_a_client_revoked_during_the_question_does_not_resume(master, satellites):
    a = satellites()
    peer, namespace = a.peer, a._connection.session_namespace
    question = Question(a._connection)
    b = satellites()
    master.db.delete_client(a.identity.access_key)
    question.answer(False)

    assert b._connection.session_namespace != namespace
    assert peer not in master.hm_protocol.clients


def test_resume_after_a_restart_of_the_node(master, satellites):
    a = satellites()
    _ask(a, "before")
    peer = a.peer
    restarted = MasterNode.create("M0", db=master.db)
    restarted.hm_protocol.identity = master.hm_protocol.identity
    a.disconnect()
    try:
        a._master = restarted
        hivescope_node._deliver(
            lambda: restarted.network_protocol.connect_satellite(a))
        _ask(a, "after")

        assert a.peer == peer
        assert (_layer1(_request(restarted, "after"))
                == _layer1(_request(master, "before")))
    finally:
        restarted.cleanup()


def test_a_relay_resumes_the_sessions_of_its_satellites(master, satellites):
    """A relay is one connection that declares one session for each satellite."""
    relay = satellites()
    _ask(relay, "leaf one", session="ns:one")
    _ask(relay, "leaf two", session="ns:two")
    question = Question(relay._connection)

    relay = satellites()
    question.answer(False)
    _reply(master, _request(master, "leaf one"), "for one")
    _reply(master, _request(master, "leaf two"), "for two")

    assert _heard(relay) == [("for one", "ns:one"), ("for two", "ns:two")]
