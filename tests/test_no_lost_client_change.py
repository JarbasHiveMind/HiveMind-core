"""The server and a command write one client list, and no change is lost.

Each test lets a second ``ClientDatabase``, as in another process, write
between the read and the write of the first one.
"""
import json
from contextlib import contextmanager
from dataclasses import dataclass
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner
from hivemind_plugin_manager.database import AbstractRemoteDB, Client

from hivemind_core import scripts
from hivemind_core.database import EDIT_ATTEMPTS, ClientDatabase
from hivemind_core.protocol import (HiveMindClientConnection,
                                    HiveMindListenerProtocol,
                                    IntercomPinUnavailable)
from hivemind_core.service import HiveMindService

KEY = "a-key"


@pytest.fixture(params=["hivemind-sqlite-db-plugin", "hivemind-json-db-plugin"])
def open_db(request, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    config = {"module": request.param, request.param: {"name": "clients"}}
    return lambda: ClientDatabase(config)


@pytest.fixture
def db(open_db):
    db = open_db()
    assert db.add_client("kitchen", KEY, password="p")
    db.commit()
    return db


@contextmanager
def _before_each_write(db, write):
    """Call ``write`` when ``db`` has read a row and is about to write it."""
    def first(method):
        def write_then_call(*args):
            write()
            return method(*args)
        return write_then_call

    with patch.object(db.db, "replace_item_if_unchanged",
                      first(db.db.replace_item_if_unchanged)), \
            patch.object(db.db, "touch_item", first(db.db.touch_item)):
        yield


def _revoke(open_db):
    with open_db() as other:
        other.delete_client(KEY)


def _note(client):
    client.metadata["note"] = "n"


def _grant(client):
    client.allowed_types.append("speak")


def _rows(open_db):
    return sorted(open_db(), key=lambda c: c.client_id)


def test_an_edit_keeps_the_change_of_another_process(db, open_db):
    with _before_each_write(db, lambda: open_db().edit_client(1, lambda c: setattr(c, "name", "hall"))):
        saved = db.edit_client(1, _grant)

    for row in (saved, *_rows(open_db)):
        assert (row.name, row.allowed_types) == ("hall", ["speak"])


def test_an_edit_does_not_undo_a_revoke(db, open_db):
    with _before_each_write(db, lambda: _revoke(open_db)):
        assert db.edit_client(1, _grant, KEY) is None

    assert [c.api_key for c in _rows(open_db)] == ["revoked"]


def test_an_edit_that_is_always_late_raises(db, open_db):
    names = iter(range(EDIT_ATTEMPTS + 1))

    def rename():
        open_db().edit_client(1, lambda c, n=next(names): setattr(c, "name", str(n)))

    with _before_each_write(db, rename), pytest.raises(RuntimeError):
        db.edit_client(1, _grant)

    assert [c.name for c in _rows(open_db)] == [str(EDIT_ATTEMPTS - 1)]


def test_an_edit_of_a_missing_client_or_a_wrong_key_changes_nothing(db, open_db):
    assert db.edit_client(2, _grant) is None
    assert db.edit_client(1, _grant, "other") is None
    assert not db.touch_client(1, "other", 9.0)
    assert [(c.allowed_types, c.last_seen) for c in _rows(open_db)] == [([], -1)]


def test_a_new_client_does_not_replace_one_after_a_gap(open_db):
    db = open_db()
    assert db.db.add_item(Client(2, "first")) and db.commit()

    assert db.add_client("second", "second-key")

    assert [c.api_key for c in _rows(open_db)] == ["first", "second-key"]


def test_two_adds_at_the_same_time_keep_both_clients(open_db):
    db = open_db()
    look_up = db.db.get_client_by_api_key

    def look_up_then_add(key):
        found = look_up(key)
        assert open_db().add_client("other", "other-key")
        return found

    with patch.object(db.db, "get_client_by_api_key", look_up_then_add):
        assert db.add_client("mine", "my-key")

    assert {c.name for c in _rows(open_db)} == {"other", "mine"}


def test_the_second_add_with_one_key_fails(open_db):
    db = open_db()
    look_up = db.db.get_client_by_api_key

    def look_up_then_add(key):
        found = look_up(key)
        assert open_db().add_client("other", key)
        return found

    with patch.object(db.db, "get_client_by_api_key", look_up_then_add):
        assert db.add_client("mine", KEY) is False

    assert [c.name for c in _rows(open_db)] == ["other"]


def test_add_client_refuses_the_mark_of_a_revoked_client(open_db, monkeypatch):
    monkeypatch.setattr(scripts, "ClientDatabase", open_db)
    result = CliRunner().invoke(scripts.hmcore_cmds,
                                ["add-client", "--access-key", "revoked"])
    assert result.exit_code == 1
    assert result.output == ("Error: 'revoked' is not an access key, "
                             "it marks a revoked client.\n")
    assert open_db().add_client("a", "revoked") is False
    assert _rows(open_db) == []

    with open_db() as db:
        db.add_client("b", KEY)
        db.delete_client(KEY)
        db.commit()
        before = _rows(open_db)
        assert db.add_client("a", "revoked", admin=True) is False
    assert _rows(open_db) == before


# --- the writes of the server

WRITES = {
    "noise pin": lambda proto, client: proto._pin_client_noise_key(client, "pin"),
    "intercom pin": lambda proto, client: proto._pin_intercom_key(client, "pin"),
    "noise psk": lambda proto, client: proto._persist_noise_psk(
        client, (b"password", "node"), b"k" * 32),
    "last seen": lambda proto, client: proto.update_last_seen(client),
}


@pytest.fixture
def server(db, monkeypatch):
    monkeypatch.setattr(HiveMindListenerProtocol, "_node_id", "node")
    proto = HiveMindListenerProtocol(agent_protocol=MagicMock(), db=db)
    client = HiveMindClientConnection(
        key=KEY, send_msg=MagicMock(), disconnect=MagicMock(), hm_protocol=proto,
        noise_transport=MagicMock())
    return proto, client


@pytest.mark.parametrize("write", WRITES)
def test_the_server_saves(write, server, open_db):
    WRITES[write](*server)

    row, = _rows(open_db)
    assert row.api_key == KEY
    assert row.last_seen > 0 if write == "last seen" else row.metadata


@pytest.mark.parametrize("write", WRITES)
def test_the_server_does_not_undo_a_revoke(write, server, db, open_db):
    proto, client = server
    client.resolve_user(db)

    with _before_each_write(db, lambda: _revoke(open_db)):
        if write == "intercom pin":
            with pytest.raises(IntercomPinUnavailable):
                WRITES[write](proto, client)
        else:
            WRITES[write](proto, client)

    row, = _rows(open_db)
    assert (row.api_key, row.last_seen, row.metadata) == ("revoked", -1, {})


@pytest.mark.parametrize("write", WRITES)
def test_the_server_keeps_a_change_of_a_command(write, server, db, open_db):
    proto, client = server
    client.resolve_user(db)

    with _before_each_write(db, lambda: open_db().edit_client(1, _note)):
        WRITES[write](proto, client)

    row, = _rows(open_db)
    assert row.metadata.pop("note") == "n"
    assert row.last_seen > 0 if write == "last seen" else row.metadata


def _finish_handshake(proto, client, key):
    client.noise_transport = None
    client.noise_handshake = MagicMock()
    with patch("hivemind_core.protocol.NoiseTransport",
               return_value=MagicMock(remote_static_key=key)):
        proto._finish_noise_handshake(client)


@pytest.mark.parametrize("key, accepted", [("stored", True), ("other", False)])
def test_the_first_stored_noise_key_stays(key, accepted, server, db, open_db):
    proto, client = server

    def store():
        open_db().edit_client(1, lambda c: c.metadata.update(noise_pubkey="stored"))

    with _before_each_write(db, store):
        _finish_handshake(proto, client, key)

    row, = _rows(open_db)
    assert row.metadata["noise_pubkey"] == "stored"
    assert (client.noise_transport is not None) is accepted
    if accepted:
        client.disconnect.assert_not_called()
    else:
        client.disconnect.assert_called_once_with(
            1008, "client Noise static key contradicts the pinned key")


def test_the_first_stored_intercom_key_stays(server, db, open_db):
    proto, client = server

    def store():
        open_db().edit_client(1, lambda c: c.metadata.update(intercom_pubkey="stored"))

    with _before_each_write(db, store):
        pinned = proto._pin_intercom_key(client, "other")

    row, = _rows(open_db)
    assert row.metadata["intercom_pubkey"] == "stored"
    assert pinned == proto._pinned_intercom_key(client) == "stored"


def test_a_failed_last_seen_waits_for_the_interval(server, db):
    """The write can wait for a lock on the thread that serves all clients."""
    proto, client = server
    proto.last_seen_update_interval = 60.0
    clock = [100.0]

    def locked(*args):
        clock[0] += 90  # the wait is longer than the interval
        raise OSError("locked")

    with patch.object(db.db, "touch_item", side_effect=locked) as write, \
            patch("hivemind_core.protocol.time.monotonic", lambda: clock[0]), \
            patch("hivemind_core.protocol.LOG") as log:
        for _ in range(5):
            proto.update_last_seen(client)
    assert write.call_count == 1
    log.error.assert_called_once()
    log.exception.assert_not_called()
    client.disconnect.assert_not_called()

    with patch("hivemind_core.protocol.time.monotonic", lambda: clock[0] + 61):
        proto.update_last_seen(client)
    assert db.get_client_by_id(1).last_seen > 0


@pytest.mark.parametrize("hidden", ["the write", "the write and the read"])
def test_a_read_that_the_plugin_hides_is_not_a_revoke(hidden, server, db):
    """touch_item answers False, and the lookup None, when an old plugin
    could not read the store."""
    proto, client = server
    client.resolve_user(db)
    with patch.object(db.db, "touch_item", return_value=False):
        if hidden == "the write":
            proto.update_last_seen(client)
        else:
            with patch.object(db.db, "get_client_by_id", return_value=None), \
                    patch.object(db.db, "refresh", return_value=None):
                proto.update_last_seen(client)
    client.disconnect.assert_not_called()
    assert not client.disconnected

    proto.update_last_seen(client)
    assert db.get_client_by_id(1).last_seen > 0


def test_a_revoke_that_the_write_finds_closes_the_connection(server, db, open_db):
    proto, client = server
    client.resolve_user(db)
    _revoke(open_db)
    proto.update_last_seen(client)
    client.disconnect.assert_called()


@pytest.mark.parametrize("atomic", [True, False])
def test_the_server_warns_about_a_plugin_that_can_lose_a_change(atomic):
    db = MagicMock()
    db.db.atomic_writes = atomic
    service = HiveMindService(identity=MagicMock(), db=db)
    with patch("hivemind_core.service.LOG") as log, \
            patch("hivemind_core.service.init_server_config"), \
            patch("hivemind_core.service.get_agent_protocol", side_effect=KeyError):
        with pytest.raises(KeyError):
            service.run()
    assert log.warning.called is not atomic


@pytest.mark.parametrize("method", ["insert_item", "get_client_by_api_key"])
def test_add_client_does_not_blame_the_key_for_a_damaged_record(open_db, db, monkeypatch, method):
    """Redis raises JSONDecodeError for one, a ValueError like a refused key."""
    before = _rows(open_db)

    def damaged(self, *args):
        raise json.JSONDecodeError("damaged record", "{", 1)

    monkeypatch.setattr(type(db.db), method, damaged)
    monkeypatch.setattr(scripts, "ClientDatabase", open_db)
    result = CliRunner().invoke(scripts.hmcore_cmds,
                                ["add-client", "--access-key", "new-key"])

    assert result.exit_code == 1
    assert "is not an access key" not in f"{result.output} {result.exception}"
    assert "Credentials added" not in result.output
    assert _rows(open_db) == before


def test_edit_client_returns_the_row_as_saved(db):
    assert db.touch_client(1, KEY, 5.0)

    def change(client):
        client.name = "new"
        client.last_seen = 77.0

    saved = db.edit_client(1, change)
    assert (saved.name, saved.last_seen) == ("new", 5.0)
    assert db.get_client_by_id(1).last_seen == 5.0


@dataclass
class OldPlugin(AbstractRemoteDB):
    """A plugin released before insert_item, replace_item_if_unchanged and
    touch_item, for example an installed Redis plugin that was not updated."""

    def __post_init__(self):
        self.rows = {}

    def add_item(self, client):
        self.rows[client.client_id] = client.serialize()
        return True

    def search_by_value(self, key, val):
        return [c for c in self if getattr(c, key) == val]

    def __len__(self):
        return len(self.rows)

    def __iter__(self):
        return iter([Client.deserialize(row) for row in self.rows.values()])


def test_a_plugin_without_the_new_operations_works_as_before(monkeypatch):
    monkeypatch.setattr("hivemind_core.database.DatabaseFactory.get_class",
                        lambda name: OldPlugin)
    db = ClientDatabase({"module": "old"})

    assert db.add_client("a", KEY, password="p")
    assert db.add_client("b", "b-key")
    assert db.edit_client(1, _note, KEY).metadata == {"note": "n"}
    assert db.touch_client(1, KEY, 5.0)
    row = db.get_client_by_api_key(KEY)
    assert (row.client_id, row.name, row.password, row.metadata, row.last_seen) == \
        (1, "a", "p", {"note": "n"}, 5.0)

    assert db.delete_client(KEY)
    assert db.get_client_by_api_key(KEY) is None
    assert not db.touch_client(1, KEY, 6.0)
    assert db.edit_client(1, _note, KEY) is None
    assert [(c.client_id, c.api_key) for c in db] == [(1, "revoked"), (2, "b-key")]
    assert db.db.atomic_writes is False  # the server warns at its start
