"""The commands show each record of the store as it is, and an ID selects the
client with that ID. A person who can write to the store chooses each field of
a record, the ID included.
"""
import pytest
from click.testing import CliRunner
from hivemind_plugin_manager.database import Client

from hivemind_core.database import ClientDatabase
from hivemind_core.scripts import hmcore_cmds

ERASE = "\x1b[2J\x1b[H"


def xfail(issue):
    return pytest.mark.xfail(strict=True, raises=AssertionError,
                             reason=f"HiveMind-core#{issue}")


def add_records(*records):
    with ClientDatabase() as db:
        for record in records:
            assert db.db.add_item(Client(**{"name": "tablet", **record}))
        assert db.db.commit()


def run(*args, **kwargs):
    # a wide terminal: the table cuts a long value
    return CliRunner(env={"COLUMNS": "200"}).invoke(hmcore_cmds, args, **kwargs)


def can_connect(api_key):
    with ClientDatabase() as db:
        return db.get_client_by_api_key(api_key) is not None


@pytest.mark.parametrize("command", ["list-clients", "export-clients"])
@pytest.mark.parametrize("client_id", [1, pytest.param(-1, marks=xfail(507))])
def test_each_client_that_can_connect_is_shown(command, client_id):
    add_records({"client_id": client_id, "api_key": "tablet-key"})
    assert can_connect("tablet-key")

    assert "tablet-key" in run(command).output


@xfail(507)
def test_the_prompt_offers_a_client_with_a_negative_id():
    add_records({"client_id": -1, "api_key": "tablet-key"},
                {"client_id": 2, "api_key": "tv-key"})

    result = run("delete-client", "--yes", input="-1\n")

    assert result.exit_code == 0, result.output
    assert not can_connect("tablet-key")
    assert can_connect("tv-key")


@pytest.mark.parametrize("other_key", ["other-key", pytest.param("1", marks=xfail(508))])
def test_an_id_selects_the_client_with_that_id(other_key):
    add_records({"client_id": 1, "api_key": "tablet-key"},
                {"client_id": 2, "api_key": other_key})

    run("delete-client", "1", "--yes")

    assert not can_connect("tablet-key")
    assert can_connect(other_key)


@pytest.mark.parametrize("key", ["tablet-key", "7", "01"])
def test_an_access_key_that_is_no_id_selects_its_client(key):
    add_records({"client_id": 1, "api_key": "tv-key"},
                {"client_id": 2, "api_key": key})

    run("delete-client", key, "--yes")

    assert not can_connect(key)
    assert can_connect("tv-key")


@xfail(508)
def test_deleting_each_listed_id_leaves_no_client():
    # each record has the ID of another one as its access key
    add_records({"client_id": 1, "api_key": "tablet-key"},
                {"client_id": 2, "api_key": "1"}, {"client_id": 3, "api_key": "2"})

    for client_id in ("1", "2", "3"):
        run("delete-client", client_id, "--yes")

    with ClientDatabase() as db:
        assert {client.api_key for client in db} == {"revoked"}


@xfail(511)
@pytest.mark.parametrize("field", ["name", "password", "api_key"])
@pytest.mark.parametrize("command", [["list-clients"], ["delete-client", "1", "--yes"]])
def test_no_control_code_of_a_record_reaches_the_terminal(command, field):
    add_records({"client_id": 1, "api_key": "tv-key", field: f"{ERASE}tv\nNot revoked: []"})

    result = run(*command)

    assert result.exit_code == 0, result.output
    assert "\x1b" not in result.output
    assert r"\x1b[2J\x1b[Htv\nNot revoked: []" in result.output


# the test runs each command twice: most of them print another line when there
# is nothing left to change
@xfail(511)
@pytest.mark.parametrize("command", [
    ["rename-client", "1", "--name", "hall"],
    ["reset-noise-pin", "1"],
    ["make-admin", "1"],
    ["revoke-admin", "1"],
    ["allow-msg", "speak", "1"],
    ["blacklist-msg", "speak", "1"],
    ["allow-broadcast", "1"],
    ["blacklist-broadcast", "1"],
    ["allow-escalate", "1"],
    ["blacklist-escalate", "1"],
    ["blacklist-skill", "a", "1"],
    ["allow-skill", "a", "1"],
    ["set-metadata", "1", "--key", "room", "--value", "hall"],
    ["add-client", "--access-key", "tv-key"],
], ids=lambda command: command[0])
def test_each_command_escapes_the_name(command):
    add_records({"client_id": 1, "api_key": "tv-key", "name": f"{ERASE}tv",
                 "metadata": {"noise_pubkey": "pin"}})

    output = run(*command).output + run(*command).output

    assert "\x1b" not in output
    assert r"\x1b[2J\x1b[Htv" in output


@xfail(511)
def test_the_prompts_escape_the_name():
    add_records({"client_id": 1, "api_key": "tv-key", "name": f"{ERASE}tv"},
                {"client_id": 2, "api_key": "tablet-key"})

    output = run("delete-client", input="1\nn\n").output

    assert "\x1b" not in output
    # the table of clients, then the question
    assert output.count(r"\x1b[2J\x1b[Htv") == 2
    assert can_connect("tv-key")


@xfail(511)
def test_set_metadata_escapes_the_metadata():
    add_records({"client_id": 1, "api_key": "tv-key",
                 "metadata": {"note": "\x9b2J\u202e"}})

    output = run("set-metadata", "1", "--key", "room", "--value", "hall").output

    assert r'"note": "\x9b2J\u202e"' in output


@xfail(511)
@pytest.mark.parametrize("name", ["[/red]", "[red]tv[/red]", ":tv:"])
def test_the_table_shows_the_markup_of_a_name_as_text(name):
    add_records({"client_id": 1, "api_key": "tv-key", "name": name})

    assert name in run("list-clients").output


def test_a_client_without_a_password_has_an_empty_cell():
    add_records({"client_id": 1, "api_key": "tv-key", "name": "sala de estar ção 📺"})

    output = run("list-clients").output

    assert "sala de estar ção 📺" in output
    assert "None" not in output
