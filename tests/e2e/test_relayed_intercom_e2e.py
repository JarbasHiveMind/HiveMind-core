"""An INTERCOM for the server that arrives through a relay.

M0 -> R0 (relay) -> S0 and S1. M0 paired with S0 earlier, so it holds the key
of S0. It has never seen S1. The origin of an INTERCOM is the owner of the key
that signed it, not the connection that delivered it (HIVEMIND-CRYPTO-1 §4).
"""
from dataclasses import replace

import pytest

pytest.importorskip("hivescope")

from hivemind_bus_client.encryption import hybrid_encrypt  # noqa: E402
from hivemind_bus_client.message import HiveMessage, HiveMessageType  # noqa: E402
from hivescope import Link, TopologyBuilder  # noqa: E402
from ovos_bus_client.message import Message  # noqa: E402
from ovos_bus_client.session import Session  # noqa: E402
from poorman_handshake.asymmetric.utils import load_RSA_key  # noqa: E402

UTTERANCE = "recognizer_loop:utterance"


class Mesh:
    def __init__(self):
        self.topology = TopologyBuilder()
        self.master = self.topology.add_master("M0")
        self.relay = self.topology.add_relay(
            "R0", upstream=self.master, link=Link(), allowed_types=[UTTERANCE])
        listener = self.relay.listener
        self.known = self.topology.add_satellite("S0", listener, link=Link())
        self.unknown = self.topology.add_satellite("S1", listener, link=Link())

    def start(self):
        # S0 pairs with M0, then moves behind the relay
        self.known.connect(self.master, link=Link(host="ws://m0"),
                           allowed_types=[UTTERANCE])
        self.known.disconnect()
        self.topology.start_all()
        return self

    def envelope(self, signer, inner=None):
        """What ``emit_intercom`` of ``signer`` builds for M0."""
        inner = inner or HiveMessage(HiveMessageType.BUS, payload=Message(
            UTTERANCE, {"utterances": ["hello"]},
            {"session": Session("abc", lang="pt-PT").serialize()}))
        payload = hybrid_encrypt(
            self.master.identity.public_key, inner.serialize(),
            sign_key=load_RSA_key(signer.identity.private_key))
        return HiveMessage(HiveMessageType.INTERCOM, payload=payload,
                           target_pubkey=self.master.identity.public_key)

    def send(self, sender, intercom, wrapper=HiveMessageType.PROPAGATE):
        sender.send(HiveMessage(wrapper, payload=intercom))
        # the relay did hand the frame to the server
        self.master.recorder.assert_received(wrapper.value, direction="in")

    @property
    def arrived(self):
        return self.master.agent_protocol.last_injected(UTTERANCE)


def make_admin(mesh, satellite):
    mesh.master.update_satellite(satellite.identity.access_key, is_admin=True)
    mesh.master.hm_protocol.clients[satellite.peer].invalidate_user()


@pytest.fixture
def new_mesh():
    """A mesh where S0 has not paired with M0."""
    mesh = Mesh()
    try:
        yield mesh
    finally:
        mesh.topology.stop_all()


@pytest.fixture
def mesh(new_mesh):
    return new_mesh.start()


@pytest.mark.parametrize("wrapper", [HiveMessageType.PROPAGATE,
                                     HiveMessageType.ESCALATE])
def test_the_intercom_of_a_known_satellite_arrives_through_a_relay(mesh, wrapper):
    mesh.send(mesh.known, mesh.envelope(mesh.known), wrapper)

    assert mesh.arrived is not None
    assert mesh.arrived.data["utterances"] == ["hello"]
    assert mesh.arrived.context["session"]["lang"] == "pt-PT"
    # the connection that delivered it, as for any message from below a relay
    assert mesh.arrived.context["source"] == mesh.relay.upstream.peer


def test_the_intercom_of_the_relay_itself_arrives(mesh):
    mesh.send(mesh.relay.upstream, mesh.envelope(mesh.relay.upstream))

    assert mesh.arrived.context["source"] == mesh.relay.upstream.peer


def test_the_intercom_of_an_unknown_satellite_is_refused(mesh):
    mesh.send(mesh.unknown, mesh.envelope(mesh.unknown))

    assert mesh.arrived is None


def test_the_intercom_of_a_revoked_satellite_is_refused(mesh):
    """The server still has the key in memory, from the time before."""
    key = mesh.known.identity.access_key
    assert key in mesh.master.hm_protocol.trusted_pubkeys
    mesh.master.revoke_satellite(key)

    mesh.send(mesh.known, mesh.envelope(mesh.known))

    assert mesh.arrived is None


def test_a_revoked_row_that_still_has_its_key_is_refused(mesh):
    """A write of the server that races with a revoke puts the key back."""
    key, db = mesh.known.identity.access_key, mesh.master.db
    row = db.get_client_by_api_key(key)
    mesh.master.revoke_satellite(key)
    db.update_item(replace(row, api_key="revoked"))

    mesh.send(mesh.known, mesh.envelope(mesh.known))

    assert mesh.arrived is None


def test_the_intercom_is_refused_when_the_pins_are_unreadable(mesh, monkeypatch):
    def fail(_):
        raise OSError("database down")

    monkeypatch.setattr(type(mesh.master.db), "__iter__", fail)
    errors = []
    monkeypatch.setattr("hivemind_core.protocol.LOG.error", errors.append)

    mesh.send(mesh.known, mesh.envelope(mesh.known))

    assert mesh.arrived is None
    # and not "no client of this server has the key"
    assert errors == [f"INTERCOM from {mesh.relay.upstream.peer} dropped: "
                      "cannot read the INTERCOM pins: database down"]


def test_a_relay_can_not_name_another_sender(mesh):
    """The relay signs a message that says it is from S0."""
    claim = HiveMessage(HiveMessageType.BUS, payload=Message(
        UTTERANCE, {"utterances": ["hello"]},
        {"source": "S0::abc", "peer": "S0::abc"}))
    intercom = mesh.envelope(mesh.relay.upstream, claim)
    intercom.update_source_peer("S0::abc")

    mesh.send(mesh.relay.upstream, intercom)

    assert mesh.arrived.context["source"] == mesh.relay.upstream.peer
    assert mesh.arrived.context["peer"] == mesh.relay.upstream.peer


def test_the_relay_needs_the_right_to_send_the_message(mesh):
    """A relay that repeats a message of S0 gets no right that it lacks."""
    mesh.master.update_satellite(mesh.relay.upstream.identity.access_key,
                                 allowed_types=[])
    mesh.master.hm_protocol.clients[mesh.relay.upstream.peer].invalidate_user()

    mesh.send(mesh.relay.upstream, mesh.envelope(mesh.known))

    assert mesh.arrived is None


def test_the_sender_needs_the_right_to_send_the_message(mesh):
    """The relay may send it, but can not see that S0 may not."""
    mesh.master.update_satellite(mesh.known.identity.access_key,
                                 allowed_types=[])

    mesh.send(mesh.known, mesh.envelope(mesh.known))

    assert mesh.arrived is None


def first_row_with_the_key_of(mesh, satellite):
    return next(row for row in mesh.master.db
                if row.metadata.get("intercom_pubkey") == satellite.identity.public_key)


def test_an_older_client_of_the_same_satellite_does_not_block_it(new_mesh):
    """The operator added S0 a second time. The first client has no rights."""
    new_mesh.known.connect(new_mesh.master, link=Link(host="ws://m0"),
                           allowed_types=[])
    new_mesh.known.disconnect()
    new_mesh.known.identity.access_key = None  # the next connect adds a client
    mesh = new_mesh.start()
    assert first_row_with_the_key_of(mesh, mesh.known).allowed_types == []

    mesh.send(mesh.known, mesh.envelope(mesh.known))

    assert mesh.arrived is not None


def test_a_client_that_announces_the_key_of_a_satellite_does_not_block_it(new_mesh):
    """S2 has no rights. It says in its first HELLO that the key of S0 is its own."""
    other = new_mesh.topology.add_satellite("S2", new_mesh.master, link=Link())
    other.identity.public_key = new_mesh.known.identity.public_key
    other.connect(new_mesh.master, link=Link(), allowed_types=[])
    mesh = new_mesh.start()
    assert (first_row_with_the_key_of(mesh, mesh.known).api_key
            == other.identity.access_key)

    mesh.send(mesh.known, mesh.envelope(mesh.known))

    assert mesh.arrived is not None


def test_the_rights_of_two_clients_with_one_key_do_not_add_up(new_mesh):
    """One may send the type. The other one is an administrator, as the relay is."""
    new_mesh.known.connect(new_mesh.master, link=Link(host="ws://m0"),
                           allowed_types=[])
    new_mesh.known.disconnect()
    new_mesh.master.update_satellite(new_mesh.known.identity.access_key,
                                     is_admin=True)
    new_mesh.known.identity.access_key = None  # the next connect adds a client
    mesh = new_mesh.start()
    make_admin(mesh, mesh.relay.upstream)

    mesh.send(mesh.known, mesh.envelope(mesh.known))

    assert mesh.arrived is None


@pytest.mark.parametrize("sender_is_admin", [True, False])
def test_an_administrator_relay_carries_only_an_administrator(mesh, sender_is_admin):
    """The session of an administrator reaches the agent bus by its own name."""
    make_admin(mesh, mesh.relay.upstream)
    mesh.master.update_satellite(mesh.known.identity.access_key,
                                 is_admin=sender_is_admin)

    mesh.send(mesh.known, mesh.envelope(mesh.known))

    assert (mesh.arrived is not None) is sender_is_admin


@pytest.mark.parametrize("signer, reached", [("relay", 1), ("known", 0)])
def test_only_a_bus_message_passes_a_relay(mesh, signer, reached):
    """Both are administrators, so only the type can refuse the broadcast."""
    make_admin(mesh, mesh.relay.upstream)
    mesh.master.update_satellite(mesh.known.identity.access_key, is_admin=True)
    witness = mesh.topology.add_satellite("S2", mesh.master, link=Link())
    witness.connect(mesh.master, link=Link())
    sender = mesh.relay.upstream if signer == "relay" else mesh.known
    broadcast = HiveMessage(HiveMessageType.BROADCAST, payload=HiveMessage(
        HiveMessageType.BUS, payload=Message("speak", {"utterance": "hello"})))

    mesh.send(sender, mesh.envelope(sender, broadcast))

    received = witness.recorder.received(HiveMessageType.BROADCAST.value,
                                         direction="in")
    assert len(received) == reached


@pytest.mark.parametrize("signer, reached", [("relay", 1), ("known", 0)])
def test_the_type_of_the_inner_message_is_refused_and_not_only_its_payload(
        mesh, signer, reached):
    """Both may send the bus message that this SHARED_BUS carries."""
    seen = []
    mesh.master.hm_protocol.shared_bus_callback = seen.append
    sender = mesh.relay.upstream if signer == "relay" else mesh.known

    mesh.send(sender, mesh.envelope(sender, HiveMessage(
        HiveMessageType.SHARED_BUS, payload=Message(UTTERANCE, {}))))

    assert len(seen) == reached
