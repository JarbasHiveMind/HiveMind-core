"""``migrate-db`` does not replace a client of the target without a flag."""
import pytest
from click.testing import CliRunner
from hivemind_core.database import ClientDatabase
from hivemind_core.scripts import migrate_db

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
    assert "ids: [1]." in result.output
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
