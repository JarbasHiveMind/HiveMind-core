"""A command that changes the database fails when the change is not saved.

The stores are those of the released plugins, in a folder and in files that
this user cannot write.
"""
import json
from unittest.mock import MagicMock

import pytest
from click.testing import CliRunner
from hivemind_core import scripts
from hivemind_core.database import ClientDatabase

JSON = "hivemind-json-db-plugin"
SQLITE = "hivemind-sqlite-db-plugin"

COMMANDS = {
    "add-client": ["--name", "office", "--access-key", "K2"],
    "rename-client": ["1", "--name", "bedroom"],
    "reset-noise-pin": ["1"],
    "make-admin": ["1"],
    "revoke-admin": ["2"],
    "delete-client": ["1", "--yes"],
    "allow-msg": ["speak", "1"],
    "blacklist-msg": ["recognizer_loop:utterance", "1"],
    "allow-escalate": ["2"],
    "blacklist-escalate": ["1"],
    "allow-propagate": ["2"],
    "blacklist-propagate": ["1"],
    "allow-broadcast": ["2"],
    "blacklist-broadcast": ["1"],
    "blacklist-skill": ["skill-a", "1"],
    "allow-skill": ["skill-b", "1"],
    "blacklist-intent": ["intent-a", "1"],
    "allow-intent": ["intent-b", "1"],
    "set-metadata": ["1", "--key", "room", "--value", "kitchen"],
}
#: the other commands: they do not write to the client database, or, as
#: migrate-db, have a test of their own
OTHER_COMMANDS = {"print-config", "listen", "set-bind-host", "derive-psk",
                  "list-clients", "export-clients", "migrate-db", "policy"}


class Store:
    """One database, opened anew by each command, as in a real process."""

    def __init__(self, module, folder):
        self.module = module
        self.folder = folder
        with self.open() as db:
            db.add_client("kitchen", "K0", password="p0",
                          allowed_types=["recognizer_loop:utterance"],
                          metadata={"noise_pubkey": "pin",
                                    "skill_blacklist": ["skill-b"],
                                    "intent_blacklist": ["intent-b"]})
            db.add_client("hall", "K1", password="p1", admin=True)
            hall = db.get_client_by_api_key("K1")
            hall.can_escalate = hall.can_propagate = hall.can_broadcast = False
            db.update_item(hall)

    def open(self):
        return ClientDatabase({"module": self.module, self.module: {
            "name": "clients", "subfolder": "hivemind-core"}})

    def rows(self):
        return [json.loads(client.serialize()) for client in self.open()]

    def lock(self):
        for file in self.folder.iterdir():
            file.chmod(0o444)
        self.folder.chmod(0o555)

    def unlock(self):
        self.folder.chmod(0o755)
        for file in self.folder.iterdir():
            file.chmod(0o644)


@pytest.fixture(params=[JSON, SQLITE])
def store(request, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    store = Store(request.param, tmp_path / "hivemind-core")
    monkeypatch.setattr(scripts, "ClientDatabase", store.open)
    yield store
    store.unlock()


def _run(command):
    return CliRunner().invoke(scripts.hmcore_cmds, [command, *COMMANDS[command]])


def test_each_command_is_covered():
    assert set(scripts.hmcore_cmds.commands) == set(COMMANDS) | OTHER_COMMANDS


@pytest.mark.parametrize("command", COMMANDS)
def test_a_command_changes_the_store(store, command):
    before = store.rows()

    result = _run(command)

    assert result.exit_code == 0, result.output
    assert store.rows() != before


@pytest.mark.parametrize("command", COMMANDS)
def test_a_command_that_cannot_save_fails(store, command):
    before = store.rows()
    success = _success_line(store, command, before)
    store.lock()

    result = _run(command)

    assert result.exit_code == 1, result.output
    assert "Error: " in result.output
    assert success not in result.output
    store.unlock()
    assert store.rows() == before


def _success_line(store, command, before):
    """What the command prints when it works, from a run whose change is
    taken back."""
    files = {file: file.read_bytes() for file in store.folder.iterdir()}
    output = _run(command).output
    for file in store.folder.iterdir():
        if file in files:
            file.write_bytes(files[file])
        else:
            file.unlink()
    assert store.rows() == before
    return next(line for line in output.splitlines()
                if line and not line.startswith("Database backend"))


def _other_process(store, change):
    """A command opens this store. Another process changes the client each
    time that the command is about to write it."""
    open_store = store.open

    def open_for_the_command():
        db = open_store()
        write = db.db.replace_item_if_unchanged

        def change_then_write(old, new):
            change(open_store(), old)
            return write(old, new)

        db.db.replace_item_if_unchanged = change_then_write
        return db

    return open_for_the_command


#: delete-client writes without a condition, and add-client makes a new row
EDITS = sorted(set(COMMANDS) - {"add-client", "delete-client"})


@pytest.mark.parametrize("command", EDITS)
def test_a_command_keeps_the_change_of_the_server(store, command, monkeypatch):
    before = {row["client_id"]: row for row in store.rows()}
    monkeypatch.setattr(scripts, "ClientDatabase", _other_process(
        store, lambda db, row: db.edit_client(
            row.client_id, lambda c: c.metadata.update(pin="new"))))

    result = _run(command)

    assert result.exit_code == 0, result.output
    changed, = [row for row in store.rows() if row != before[row["client_id"]]]
    assert changed["metadata"].pop("pin") == "new"
    assert changed != before[changed["client_id"]], "the command changed nothing"


@pytest.mark.parametrize("command", EDITS)
def test_a_command_does_not_undo_a_revoke(store, command, monkeypatch):
    monkeypatch.setattr(scripts, "ClientDatabase", _other_process(
        store, lambda db, row: db.delete_client(row.api_key) and db.commit()))

    result = _run(command)

    assert result.exit_code == 1, result.output
    assert "no longer has its access key" in result.output
    assert "revoked" in [row["api_key"] for row in store.rows()]


@pytest.mark.parametrize("answer", [
    {"return_value": False}, {"side_effect": OSError("disk full")}],
    ids=["refused", "raised"])
def test_the_server_logs_a_failed_commit(store, monkeypatch, answer):
    log = MagicMock()
    monkeypatch.setattr("hivemind_core.database.LOG", log)
    db = store.open()
    db.db.commit = MagicMock(**answer)

    with db:
        pass

    assert "did not save" in log.error.call_args.args[0]


def test_the_server_logs_a_refused_update(store, monkeypatch):
    log = MagicMock()
    monkeypatch.setattr("hivemind_core.database.LOG", log)
    db = store.open()
    db.db.update_item = MagicMock(return_value=False)

    assert db.update_item(db.get_client_by_api_key("K0")) is False

    assert "did not update client 1" in log.error.call_args.args[0]
