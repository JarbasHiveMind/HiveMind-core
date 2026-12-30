"""The commands show each record of the store as it is, and an ID selects the
client with that ID. A person who can write to the store chooses each field of
a record, the ID included.
"""
import json

import pytest
from click.testing import CliRunner
from hivemind_plugin_manager.database import Client

from hivemind_core.database import ClientDatabase
from hivemind_core.scripts import hmcore_cmds

ERASE = "\x1b[2J\x1b[H"
ERASE_SHOWN = r"\u001b[2J\u001b[H"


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
@pytest.mark.parametrize("client_id", [1, 0, -1, -2])
def test_each_client_that_can_connect_is_shown(command, client_id):
    add_records({"client_id": client_id, "api_key": "tablet-key"})
    assert can_connect("tablet-key")

    assert "tablet-key" in run(command).output


@pytest.mark.parametrize("client_id", [0, -1, -2])
def test_the_prompt_offers_each_client(client_id):
    add_records({"client_id": client_id, "api_key": "tablet-key"},
                {"client_id": 2, "api_key": "tv-key"})

    result = run("delete-client", "--yes", input=f"{client_id}\n")

    assert result.exit_code == 0, result.output
    assert not can_connect("tablet-key")
    assert can_connect("tv-key")


@pytest.mark.parametrize("other_key", ["other-key", "1"])
def test_an_id_selects_the_client_with_that_id(other_key):
    add_records({"client_id": 1, "api_key": "tablet-key"},
                {"client_id": 2, "api_key": other_key})

    run("delete-client", "1", "--yes")

    assert not can_connect("tablet-key")
    assert can_connect(other_key)


@pytest.mark.parametrize("key", ["tablet-key", "7", "01", " 1"])
def test_an_access_key_that_is_no_id_selects_its_client(key):
    add_records({"client_id": 1, "api_key": "tv-key"},
                {"client_id": 2, "api_key": key})

    run("delete-client", key, "--yes")

    assert not can_connect(key)
    assert can_connect("tv-key")


def test_another_form_of_an_id_selects_its_client():
    add_records({"client_id": 1, "api_key": "tablet-key"},
                {"client_id": 2, "api_key": "tv-key"})

    run("delete-client", "01", "--yes")

    assert not can_connect("tablet-key")
    assert can_connect("tv-key")


def test_deleting_each_listed_id_leaves_no_client():
    # each record has the ID of another one as its access key
    add_records({"client_id": 1, "api_key": "tablet-key"},
                {"client_id": 2, "api_key": "1"}, {"client_id": 3, "api_key": "2"})

    for client_id in ("1", "2", "3"):
        run("delete-client", client_id, "--yes")

    with ClientDatabase() as db:
        assert {client.api_key for client in db} == {"revoked"}


@pytest.mark.parametrize("field", ["name", "password", "api_key"])
@pytest.mark.parametrize("command", [["list-clients"], ["delete-client", "1", "--yes"]])
def test_no_control_code_of_a_record_reaches_the_terminal(command, field):
    add_records({"client_id": 1, "api_key": "tv-key", field: f"{ERASE}tv\nNot revoked: []"})

    result = run(*command)

    assert result.exit_code == 0, result.output
    assert "\x1b" not in result.output
    assert ERASE_SHOWN + r"tv\nNot revoked: []" in result.output


# the second run of a command finds nothing to change, and prints another line
@pytest.mark.parametrize("command", [
    ["reset-noise-pin", "1"],
    ["make-admin", "1"],
    ["revoke-admin", "1"],
    ["allow-msg", "speak", "1"],
    ["blacklist-msg", "stop", "1"],
    ["allow-broadcast", "1"],
    ["blacklist-broadcast", "1"],
    ["allow-escalate", "1"],
    ["blacklist-escalate", "1"],
    ["blacklist-skill", "a", "1"],
    ["allow-skill", "b", "1"],
], ids=lambda command: command[0])
def test_each_command_escapes_the_name(command):
    granted = command[0] in ("revoke-admin", "blacklist-broadcast", "blacklist-escalate")
    add_records({"client_id": 1, "api_key": "tv-key", "name": f"{ERASE}tv",
                 "is_admin": granted, "can_broadcast": granted, "can_escalate": granted,
                 "allowed_types": ["stop"],
                 "metadata": {"noise_pubkey": "pin", "skill_blacklist": ["b"]}})

    first, second = run(*command).output, run(*command).output

    assert first != second
    for output in (first, second):
        assert "\x1b" not in output
        assert f"{ERASE_SHOWN}tv" in output


@pytest.mark.parametrize("command", [
    ["rename-client", "1", "--name", "hall"],
    ["set-metadata", "1", "--key", "room", "--value", "hall"],
    ["add-client", "--access-key", "tv-key"],
], ids=lambda command: command[0])
def test_a_command_with_one_answer_escapes_the_name(command):
    add_records({"client_id": 1, "api_key": "tv-key", "name": f"{ERASE}tv"})

    output = run(*command).output

    assert "\x1b" not in output
    assert f"{ERASE_SHOWN}tv" in output


def test_the_prompts_escape_the_name():
    # another program can store a text in the place of the list of types
    add_records({"client_id": 1, "api_key": "tv-key", "name": f"{ERASE}tv"},
                {"client_id": 2, "api_key": "tablet-key", "allowed_types": f"{ERASE}all"})

    output = run("delete-client", input="1\nn\n").output

    assert "\x1b" not in output
    # the table of clients, then the question
    assert output.count(f"{ERASE_SHOWN}tv") == 2
    assert f"{ERASE_SHOWN}all" in output
    assert can_connect("tv-key")


def test_set_metadata_prints_json_with_no_control_code():
    metadata = {"note": "\x9b2J\u202e", "room": "salle\xa0à manger"}
    add_records({"client_id": 1, "api_key": "tv-key", "metadata": metadata})

    output = run("set-metadata", "1", "--key", "floor", "--value", "2").output

    assert output.rstrip("\n").isprintable()
    assert "à manger" in output
    assert json.loads(output.partition(": ")[2]) == {**metadata, "floor": 2}


@pytest.mark.parametrize("text", ["[/red]", "[red]tv[/red]", ":tv:"])
@pytest.mark.parametrize("field", ["name", "api_key", "password"])
def test_the_list_shows_markup_as_text(field, text):
    add_records({"client_id": 1, "api_key": "tv-key", field: text})

    assert text in run("list-clients").output


@pytest.mark.parametrize("text", ["[/red]", "[red]tv[/red]", ":tv:"])
def test_the_prompt_shows_markup_as_text(text):
    add_records({"client_id": 1, "api_key": "tv-key", "name": text},
                {"client_id": 2, "api_key": "tablet-key", "allowed_types": [text, ERASE]})

    output = run("make-admin", input="3\n").output

    assert output.count(text) == 2
    assert "\x1b" not in output


def test_a_client_without_a_password_has_an_empty_cell():
    add_records({"client_id": 1, "api_key": "tv-key", "name": "sala de estar ção 📺"})

    output = run("list-clients").output

    assert "sala de estar ção 📺" in output
    assert "None" not in output
