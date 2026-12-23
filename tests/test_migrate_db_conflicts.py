"""``migrate-db`` does not replace a client of the target without a flag."""
import pytest
from click.testing import CliRunner
from hivemind_core.database import ClientDatabase
from hivemind_core.scripts import delete_client, migrate_db
from hivemind_plugin_manager.database import Client

SQLITE = "hivemind-sqlite-db-plugin"
JSON = "hivemind-json-db-plugin"


def _open(module):
    return ClientDatabase({"module": module, module: {
        "name": "clients", "subfolder": "hivemind-core"}})


def _add(module, *clients):
    with _open(module) as db:
        for name, key in clients:
            db.add_client(name, key, password=f"password-of-{name}")


def _stored(module):
    return {c.client_id: (c.name, c.api_key) for c in _open(module)}


both_ways = pytest.mark.parametrize("source, target",
                                    [(SQLITE, JSON), (JSON, SQLITE)])


def _migrate(source, target, *options):
    return CliRunner().invoke(
        migrate_db, ["--from", source, "--to", target, *options])


@both_ways
def test_a_conflict_writes_nothing_and_names_the_ids(source, target):
    _add(source, ("kitchen", "K1"), ("office", "K2"), ("garage", "K3"))
    _add(target, ("bedroom", "B1"), ("office", "K2"))

    result = _migrate(source, target)

    assert result.exit_code == 1
    assert "another access key under each of these ids: [1]." in result.output
    assert "--replace" in result.output
    assert _stored(target) == {1: ("bedroom", "B1"), 2: ("office", "K2")}


@both_ways
def test_the_flag_replaces_the_client(source, target):
    _add(source, ("kitchen", "K1"))
    _add(target, ("bedroom", "B1"))

    result = _migrate(source, target, "--replace")

    assert result.exit_code == 0, result.output
    assert "these ids: [1]" in result.output
    assert _stored(target) == {1: ("kitchen", "K1")}


@both_ways
def test_a_second_run_needs_no_flag(source, target):
    _add(source, ("kitchen", "K1"))
    assert _migrate(source, target).exit_code == 0

    result = _migrate(source, target)

    assert result.exit_code == 0, result.output
    assert _stored(target) == {1: ("kitchen", "K1")}


@both_ways
def test_a_client_that_was_revoked_in_the_target_stays_revoked(source, target):
    _add(source, ("kitchen", "K1"))
    assert _migrate(source, target).exit_code == 0
    with _open(target) as db:
        assert db.delete_client("K1")

    result = _migrate(source, target)

    assert result.exit_code == 1
    assert _stored(target)[1][1] == "revoked"


@both_ways
def test_a_second_run_keeps_what_changed_in_the_target(source, target):
    _add(source, ("kitchen", "K1"), ("office", "K2"))
    assert _migrate(source, target).exit_code == 0
    with _open(target) as db:
        client = db.get_client_by_api_key("K1")
        client.can_propagate = False
        client.password = "a-newer-password-7281"
        assert db.update_item(client)
    _add(source, ("garage", "K3"))

    result = _migrate(source, target)

    assert result.exit_code == 0, result.output
    client = _open(target).get_client_by_api_key("K1")
    assert (client.can_propagate, client.password) == (
        False, "a-newer-password-7281")
    assert "Migrated 1 client(s)" in result.output  # garage
    assert (f"Client 1 keeps the values of {target} for: password, "
            f"can_propagate.") in result.output
    assert "Client 2" not in result.output  # equal in both
    assert _stored(target)[3] == ("garage", "K3")

    result = _migrate(source, target, "--replace")

    client = _open(target).get_client_by_api_key("K1")
    assert (client.can_propagate, client.password) == (True, "password-of-kitchen")
    assert "Replaced in client 1: password, can_propagate" in result.output


@both_ways
def test_an_access_key_does_not_get_a_second_id(source, target):
    _add(source, ("kitchen", "K1"), ("office", "K2"))
    _add(target, ("kitchen", "K1"), ("bedroom", "B1"), ("office", "K2"))
    before = _stored(target)

    result = _migrate(source, target)

    assert result.exit_code == 1
    assert "under each of these ids: [2]." in result.output
    assert "under each of these other ids: [3]." in result.output
    assert _stored(target) == before

    result = _migrate(source, target, "--replace")

    assert result.exit_code == 0, result.output
    assert _stored(target) == {
        1: ("kitchen", "K1"), 2: ("office", "K2"), 3: ("", "revoked")}
    assert _open(target).get_client_by_api_key("K2").client_id == 2


@both_ways
def test_a_source_with_one_key_under_two_ids_is_refused(source, target):
    _add(source, ("kitchen", "K1"))
    with _open(source) as db:
        assert db.db.add_item(Client(2, "K1", name="copy"))

    result = _migrate(source, target, "--replace")

    assert result.exit_code == 1
    assert "under the ids 1 and 2" in result.output
    assert _stored(target) == {}


@both_ways
def test_an_access_key_under_another_id_only_is_refused(source, target):
    _add(source, ("kitchen", "K1"))
    with _open(target) as db:
        assert db.db.add_item(Client(5, "K1", name="kitchen"))

    result = _migrate(source, target)

    assert result.exit_code == 1
    assert "under each of these other ids: [5]." in result.output
    assert "another access key" not in result.output
    assert _stored(target) == {5: ("kitchen", "K1")}


@both_ways
def test_two_revoked_clients_are_not_one_access_key(source, target):
    _add(source, ("kitchen", "K1"), ("office", "K2"), ("garage", "K3"))
    with _open(source) as db:
        assert db.delete_client("K1") and db.delete_client("K2")

    for _ in range(2):
        result = _migrate(source, target)
        assert result.exit_code == 0, result.output

    assert _stored(target) == {
        1: ("", "revoked"), 2: ("", "revoked"), 3: ("garage", "K3")}


@pytest.fixture
def delete_item_calls(monkeypatch):
    """Runs ``delete-client``; the write with the number ``fail_at`` fails."""
    calls = []

    def open_counted(module, fail_at=None):
        db = _open(module)
        delete_item = db.db.delete_item

        def counted(client):
            calls.append(client.client_id)
            return len(calls) != fail_at and delete_item(client)

        db.db.delete_item = counted
        return db

    def run(module, *args, fail_at=None):
        calls.clear()
        monkeypatch.setattr("hivemind_core.scripts.ClientDatabase",
                            lambda: open_counted(module, fail_at))
        return CliRunner().invoke(delete_client, [*args, "--yes"])

    run.calls, run.open = calls, open_counted
    return run


@pytest.mark.parametrize("module", [SQLITE, JSON])
@pytest.mark.parametrize("fail_at", [1, 2, 3])
def test_a_repeat_after_a_failed_write_finishes_the_revoke(
        module, fail_at, delete_item_calls):
    run = delete_item_calls
    _add(module, ("kitchen", "K1"))
    with _open(module) as db:
        for client_id in (2, 3):
            assert db.db.add_item(Client(client_id, "K1", name="copy"))

    result = run(module, "1", fail_at=fail_at)

    assert result.exit_code == 1
    assert "Revoked credentials" not in result.output
    assert len(run.calls) == fail_at  # nothing after the failed write
    assert _open(module).get_client_by_api_key("K1") is not None

    result = run(module, "1")

    assert result.exit_code == 0, result.output
    assert "Revoked credentials" in result.output
    assert _open(module).get_client_by_api_key("K1") is None
    assert set(_stored(module).values()) == {("", "revoked")}


@pytest.mark.parametrize("module", [SQLITE, JSON])
def test_a_revoked_client_is_not_written_again(module, delete_item_calls):
    run = delete_item_calls
    _add(module, *((f"client-{i}", f"K{i}") for i in range(6)))
    with _open(module) as db:
        assert all([db.delete_client(f"K{i}") for i in range(4)])

    result = run(module, "2")

    assert result.exit_code == 0
    assert "Client 2 is already revoked." in result.output
    assert "Revoked credentials" not in result.output
    assert run.calls == []

    with run.open(module) as db:  # an admin panel clears the database like this
        for client in list(db):
            db.delete_client(client.api_key)
    assert sorted(run.calls) == [5, 6]


@pytest.mark.parametrize("module", [SQLITE, JSON])
def test_delete_client_revokes_every_row_with_the_access_key(module, monkeypatch):
    _add(module, ("kitchen", "K1"), ("office", "K2"))
    with _open(module) as db:
        assert db.db.add_item(Client(3, "K1", name="copy"))
    monkeypatch.setattr("hivemind_core.scripts.ClientDatabase",
                        lambda: _open(module))

    result = CliRunner().invoke(delete_client, ["1", "--yes"])

    assert result.exit_code == 0, result.output
    assert "the same access key: [3]" in result.output
    assert _open(module).get_client_by_api_key("K1") is None
    assert _stored(module) == {
        1: ("", "revoked"), 2: ("office", "K2"), 3: ("", "revoked")}
