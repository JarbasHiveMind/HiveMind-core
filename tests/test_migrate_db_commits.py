"""``migrate-db`` reports success only for clients that the target holds."""
import pytest
from click.testing import CliRunner
from hivemind_core.database import ClientDatabase
from hivemind_core.scripts import migrate_db
from hivemind_plugin_manager import DatabaseFactory

SQLITE = "hivemind-sqlite-db-plugin"
JSON = "hivemind-json-db-plugin"


def _open(module):
    return ClientDatabase({"module": module, module: {
        "name": "clients", "subfolder": "hivemind-core"}})


def _migrate():
    return CliRunner().invoke(migrate_db, ["--from", SQLITE, "--to", JSON])


@pytest.fixture(autouse=True)
def source():
    with _open(SQLITE) as db:
        db.add_client("kitchen", "K1", password="a-long-password")
        db.add_client("office", "K2", password="another-password")


def test_the_target_holds_the_clients():
    result = _migrate()

    assert result.exit_code == 0, result.output
    assert "Migrated 2 client(s)" in result.output
    target = _open(JSON)
    assert [target.get_client_by_api_key(k).name for k in ("K1", "K2")] == \
        ["kitchen", "office"]


@pytest.mark.parametrize("method, answer", [
    ("add_item", False),   # the backend refuses a client
    ("commit", False),     # the backend cannot save
    ("commit", True),      # the backend says that it saved, and did not
])
def test_a_failed_write_is_an_error(monkeypatch, method, answer):
    monkeypatch.setattr(DatabaseFactory.get_class(JSON), method,
                        lambda self, *args: answer)

    result = _migrate()

    assert result.exit_code == 1
    assert "Error: " in result.output
    assert "Migrated" not in result.output
